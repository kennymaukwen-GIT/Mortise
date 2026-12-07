"""⑤ 設定：收版面，交出成品文件 StyledDoc（與輸出格式無關的最終設定，單位 pt）。

步驟：
  s5.source_app   來源軟體指紋（依 PDF 的 Producer、Creator）
  s5.target_mode  目標模式：同源同格式求原值；異源求最簡潔且渲染一致的設定
  s5.page_size    頁面尺寸吸附到標準規格（使用者指定的尺寸不吸附）
  s5.font_size    字級吸附（「不吸附」永遠是候選）
  s5.font         字型定案：推論的字型名稱與驗證用的替代字型分開記
  s5.paragraph    段落屬性：行距、段距、對齊
  s5.box          文字框、圖片、形狀的位置與大小
  s5.styles       歸納樣式表與主題色
  s5.tables       表格：欄寬、列高、儲存格邊距與垂直對齊、底色、框線、數字格式推論（千分位、百分比、貨幣）
  s5.masters      母片：每一頁相同位置都出現的元素
  s5.formula      Excel 公式推論（只當候選，使用者確認才寫入）
  s5.output_size  使用者指定輸出尺寸時：整頁等比例縮放到放得進目標頁面的最大比例並置中（placement 記原始內容的位置）
尚未實作：顏色吸附、比例尺一致性檢查。
"""

from __future__ import annotations

import re
from collections import Counter

from ..artifacts import (
    Align, Box, Color, Correction, ElementList, FontChoice, Layout, LineSpacing, LineSpacingMode, OutputFormat, PageSpec, Provenance,
    Quad, Role, SourceDoc, Style, StyledDoc, StyledImage, StyledPage, StyledParagraph, StyledRun, StyledShape, StyledTextBox,
    StyledVector, StyledVectorPath,
    TargetMode, TextLine, TextRun, measured,
)
from ..artifacts.common import Measured
from ..artifacts.element_list import ImageKind, ShapeGeometry
from ..config import Config
from ..decide import runtime as decide
from ..decide import s5_bold, s5_font
from ..decide.slots import BINARY_LABELS, UNKNOWN_GROUP, group_of
from ..tools.fonts import has_cjk, verification_font
from ..tools.units import to_pt

NAME = "s5"
# 7：頁面大小不影響結果的審查修正（原圖斷行的加寬方式、基準頁寬的框線與字級吸附）；8：單行格子留換行空間（_cell_wrap_room）；
# 9：學習系統的地基——粗體與字型定案改經判斷點 s5.bold、s5.font（沒有模型時結果與 8 相同），並接受粗體、斜體修正
VERSION = "9"

_APPS = [
    ("powerpoint", "powerpoint"), ("impress", "libreoffice_impress"), ("keynote", "keynote"), ("google slides", "google_slides"),
    ("microsoft word", "word"), ("word", "word"), ("writer", "libreoffice_writer"), ("google docs", "google_docs"),
    ("excel", "excel"), ("calc", "libreoffice_calc"), ("indesign", "indesign"), ("illustrator", "illustrator"),
    ("canva", "canva"), ("figma", "figma"), ("chromium", "browser"), ("skia", "browser"),
]
_FAMILY = {
    "powerpoint": "slides", "libreoffice_impress": "slides", "keynote": "slides", "google_slides": "slides",
    "word": "document", "libreoffice_writer": "document", "google_docs": "document", "excel": "sheet", "libreoffice_calc": "sheet",
}
_FORMAT_FAMILY = {OutputFormat.PPTX: "slides", OutputFormat.GOOGLE_SLIDES: "slides", OutputFormat.DOCX_FIXED: "document", OutputFormat.DOCX_FLOW: "document", OutputFormat.XLSX: "sheet"}
_ROLE_NAMES = {Role.TITLE: "標題", Role.SUBTITLE: "副標", Role.BODY: "內文", Role.CAPTION: "圖說", Role.HEADER: "頁首", Role.FOOTER: "頁尾", Role.PAGE_NUMBER: "頁碼", Role.FOOTNOTE: "註腳", Role.UNKNOWN: "文字"}


_ROT_SNAP = {"exact": 0.05, "measured": 1.0}  # 旋轉角吸附到 0、±90、180 度的容差（度）：量測值容許較大的誤差


def _box(q: Quad, w: float, measured_input: bool = False) -> Box:
    """四角 → 位置與大小（pt）。旋轉的元素以中心為準還原成未旋轉的框加角度；接近直角倍數的角度吸附過去。"""
    cx, cy = q.center.x * w, q.center.y * w
    bw, bh = q.width * w, q.height * w
    angle = q.angle_deg
    tol = _ROT_SNAP["measured" if measured_input else "exact"]
    nearest = round(angle / 90.0) * 90.0
    if abs(angle - nearest) < tol:
        angle = nearest
        if nearest in (90.0, -90.0, 270.0, -270.0):
            pass
    rotation = 0.0 if abs(angle) < 1e-9 else angle
    if rotation == 0.0 and measured_input:
        l, t, r, b = q.bbox  # 量測產線：微小傾斜視為水平，用外接矩形
        return Box(x=l * w, y=t * w, w=(r - l) * w, h=(b - t) * w)
    return Box(x=cx - bw / 2, y=cy - bh / 2, w=bw, h=bh, rotation=rotation)


def _vectors(el: ElementList, images: list[StyledImage], w: float) -> tuple[list[StyledImage], list[StyledVector]]:
    """向量圖 → 成品文件的向量圖：座標換成相對於框左上角的 pt，並在對應的圖片記上 vector_id。
    純換算，不改任何值：向量圖的路徑是③讀出來或描出來的事實，⑤不吸附、不簡化。"""
    by_id = {im.id: im for im in images}
    out: list[StyledVector] = []
    linked: dict[str, str] = {}
    for v in el.vectors:
        im = by_id.get(v.image_id)
        if im is None or not v.paths:
            continue
        l, t, r, b = v.quad.bbox
        box = Box(x=l * w, y=t * w, w=(r - l) * w, h=(b - t) * w)

        def pts(values: list[float]) -> list[float]:
            return [val * w - (box.x if i % 2 == 0 else box.y) for i, val in enumerate(values)]

        paths: list[StyledVectorPath] = []
        for vp in v.paths:
            gradient = vp.gradient
            if gradient is not None:
                coords = pts(gradient.coords[:4]) if gradient.kind == "linear" else pts(gradient.coords[:2]) + [c * w for c in gradient.coords[2:]]
                gradient = gradient.model_copy(update={"coords": coords})
            prim = vp.primitive
            if prim is not None:
                cx, cy = pts([prim.cx, prim.cy])
                prim = prim.model_copy(update={
                    "cx": cx, "cy": cy, "w": prim.w * w, "h": prim.h * w, "corner_radius": prim.corner_radius * w,
                    "points": [pts(list(pt)) for pt in prim.points],
                })
            paths.append(StyledVectorPath(
                path=[[sg[0]] + pts(list(sg[1:])) for sg in vp.path], fill=vp.fill, fill_rule=vp.fill_rule, gradient=gradient,
                stroke=vp.stroke, stroke_width_pt=(vp.stroke_width * w) if vp.stroke_width else None,
                stroke_cap=vp.stroke_cap, stroke_join=vp.stroke_join, primitive=prim,
            ))
        out.append(StyledVector(
            id=v.id, image_id=v.image_id, box=box, z=v.z, paths=paths, origin=v.origin.value,
            confidence=v.origin.confidence, kind=v.kind, render_error=v.render_error,
        ))
        linked[v.image_id] = v.id
    if linked:
        images = [im.model_copy(update={"vector_id": linked[im.id]}) if im.id in linked else im for im in images]
    return images, out


def run(doc: SourceDoc, specs: list[PageSpec], elements: list[ElementList], layout: Layout, cfg: Config, corrections: list[Correction]) -> StyledDoc:
    c = cfg.section("settings")
    subs = cfg.section("fonts").get("substitutes", {})
    sizes = cfg.section("page_sizes")
    notes: list[str] = []

    # ---------- s5.source_app ----------
    blob = " ".join(doc.metadata.get(k, "") for k in ("Creator", "Producer")).lower()
    app = next((name for needle, name in _APPS if needle in blob), "unknown")
    source_app = measured(app, 0.9 if app != "unknown" else 0.0, Provenance.INFERRED, f"{NAME}.source_app@{VERSION}")

    # ---------- s5.target_mode ----------
    wanted = {_FORMAT_FAMILY.get(f) for f in doc.intent.outputs}
    same = app != "unknown" and _FAMILY.get(app) in wanted
    target_mode = measured(TargetMode.SAME_SOURCE if same else TargetMode.CROSS_SOURCE, 0.8 if app != "unknown" else 0.5, Provenance.INFERRED, f"{NAME}.target_mode@{VERSION}")

    doc_fonts: dict = document_fonts(elements)
    doc_fonts["_palette"] = text_palette(elements, c)  # 量測產線的顏色調色盤
    doc_fonts["_bold_samples"] = bold_samples(elements, {sp.page_index: sp.page_width_pt.value for sp in specs})
    # 判斷點（s5.bold、s5.font）的頁面脈絡：每頁的輸入分組看①的判定（規格 1「輸入分組」）
    page_groups = {ref.page_index: group_of(ref.input_type.value) for ref in doc.pages}
    units_of: dict[str, list[str]] = {}  # 段落 id → 這段裡所有量測單位（給 _apply_corrections 呼叫 override()）
    pages: list[StyledPage] = []
    style_counter: Counter = Counter()
    style_role: dict[tuple, Role] = {}
    color_counter: Counter = Counter()

    for spec, el, pl in zip(specs, elements, layout.pages):
        doc_fonts["_page_px_w"] = spec.working_image_size[0]
        doc_fonts["_page_paper"] = spec.enhanced
        doc_fonts["_page_pt_w"] = spec.page_width_pt.value
        # 基準頁寬（⑦的 s7_verify.anchor_width_pt：②自己推定的頁寬，沒改尺寸時就是目前的頁寬）：
        # 使用者把頁面改大改小時，量不到的預設值（例如表格框線粗細）照同一個比例縮放；沒改尺寸時不縮放
        from .s7_verify import anchor_width_pt  # 延後匯入：s7_verify 匯入的模組比較多

        doc_fonts["_page_ref_pt_w"] = anchor_width_pt(spec, cfg) or spec.page_width_pt.value
        doc_fonts["_page_group"] = page_groups.get(spec.page_index, UNKNOWN_GROUP)
        doc_fonts["_page_median_rel"] = _page_median_rel(el)
        # ---------- s5.page_size ----------
        w = spec.page_width_pt.value
        h = w * spec.aspect_ratio
        if not spec.page_width_pt.locked:
            for name, (sw, sh) in sizes.items():
                if abs(w - sw) <= c["page_snap_tolerance_pt"] and abs(h - sh) <= c["page_snap_tolerance_pt"]:
                    w, h = float(sw), float(sh)
                    break
        # 字級吸附的尺度（見 _snap_size）：使用者把頁面設成基準頁寬的幾倍；沒改尺寸時是 1，吸附方式跟以前完全一樣
        ref = float(doc_fonts["_page_ref_pt_w"] or 0.0)
        f = spec.page_width_pt.value / ref if ref > 0 else 1.0
        doc_fonts["_snap_scale"] = 1.0 if abs(f - 1.0) < 1e-3 else f
        lines = {t.id: t for t in el.texts}
        pars = {p.id: p for p in pl.paragraphs}
        for p in pl.paragraphs:
            units_of[p.id] = [_unit(lines[lid], j) for lid in p.line_ids if lid in lines for j, r in enumerate(lines[lid].runs) if _measured_run(r)]
        text_boxes: list[StyledTextBox] = []
        for tb in pl.text_boxes:
            sps: list[StyledParagraph] = []
            box = _box(tb.quad, w, el.production_line.value == "image")
            single = sum(len(pars[pid].line_ids) for pid in tb.paragraph_ids) == 1
            wrap = not (single and c["single_line_no_wrap"])
            breaks: list[tuple[list[StyledRun], float, list[int]]] = []  # 各段（字、首行縮排、原圖每行第一個字的序號）
            for i, pid in enumerate(tb.paragraph_ids):
                p = pars[pid]
                p_lines = [lines[i2] for i2 in p.line_ids]
                runs = _runs(p_lines, p.joiners, w, c, subs, doc_fonts)
                if wrap:
                    indent = p.first_line_indent * w
                    runs = _keep_breaks(runs, lambda: _runs(p_lines, p.joiners, w, c, subs, doc_fonts, snap=False), box.w, indent, _slack_pt(c, w))
                    breaks.append((runs, indent, _source_starts(p_lines, p.joiners)))
                for r in runs:
                    sig = (r.font.family.value, r.size_pt.value, r.bold, r.italic, r.color.hex)
                    style_counter[sig] += len(r.text)
                    style_role.setdefault(sig, p.role.value)
                    color_counter[r.color.hex] += len(r.text)
                spacing = _line_spacing(p_lines, p.line_pitch, runs, w, c, same, spec.working_image_size[0])
                gap = tb.space_between[i] * w if i < len(tb.space_between) else 0.0
                sps.append(
                    StyledParagraph(
                        id=p.id, runs=runs, align=p.alignment.value, line_spacing=spacing,
                        space_after_pt=round(gap, 1), first_line_indent_pt=round(p.first_line_indent * w, 1),
                        role=p.role.value, source_line_count=len(p.line_ids),
                    )
                )
            if wrap and sps:
                need = _fit_source_breaks(breaks, box.w)  # 原圖的斷行在原框寬裡排不下：加寬到剛好排得下（見函式說明）
                if need is not None:
                    d = need - box.w
                    align = sps[0].align
                    dx = 0.0 if align in (Align.LEFT, Align.JUSTIFY) else (-d if align == Align.RIGHT else -d / 2)
                    box = box.model_copy(update={"x": box.x + dx, "w": need})
            if wrap:
                # 多留一點寬度，降低目標軟體因字寬略有出入而提早折行的機率；位置依對齊方式錨定
                slack = _slack_pt(c, w)
                align = sps[0].align
                dx = 0.0 if align in (Align.LEFT, Align.JUSTIFY) else (-slack if align == Align.RIGHT else -slack / 2)
                box = box.model_copy(update={"x": box.x + dx, "w": box.w + slack})
            first_line = lines[pars[tb.paragraph_ids[0]].line_ids[0]] if tb.paragraph_ids else None
            first_baseline = None
            if first_line is not None and abs(box.rotation) < 1e-9:
                first_baseline = round(first_line.baseline[0].y * w - box.y, 3)
            elif first_line is not None:
                # 旋轉的框：基線到框上緣的距離沿框自身的方向量
                import math as _m

                a = _m.radians(box.rotation)
                cx, cy = box.x + box.w / 2, box.y + box.h / 2
                bx, by = first_line.baseline[0].x * w - cx, first_line.baseline[0].y * w - cy
                first_baseline = round(-bx * _m.sin(a) + by * _m.cos(a) + box.h / 2, 3)
            text_boxes.append(StyledTextBox(id=tb.id, box=box, z=tb.z, paragraphs=sps, wrap=wrap, first_baseline_pt=first_baseline))

        images = [StyledImage(id=im.id, box=_box(im.quad, w, el.production_line.value == "image"), z=im.z, image=im.image) for im in el.images]
        images, vectors = _vectors(el, images, w)
        if any(im.kind.value == ImageKind.SHADOW for im in el.images):
            notes.append(f"第 {spec.page_index + 1} 頁：形狀的陰影在來源檔中是點陣圖，照原樣保留為圖片，不是可調整的陰影效果。")
        shapes = []
        for s in el.shapes:
            if s.is_page_background:
                continue
            if s.geometry == ShapeGeometry.LINE:
                x0, y0, x1, y1 = s.quad.tl.x * w, s.quad.tl.y * w, s.quad.tr.x * w, s.quad.tr.y * w
                bx = Box(x=min(x0, x1), y=min(y0, y1), w=abs(x1 - x0), h=abs(y1 - y0))
                # 用 rotation 記方向：0 表示左上到右下，1 表示左下到右上
                bx = bx.model_copy(update={"rotation": 1.0 if (x1 - x0) * (y1 - y0) < 0 else 0.0})
            else:
                bx = _box(s.quad, w, el.production_line.value == "image")
            if s.fill:
                color_counter[s.fill.hex] += 50
            path_pt: list[list[float]] = []
            if s.geometry == ShapeGeometry.PATH:
                for sg in s.path:
                    if sg[0] == 3:
                        path_pt.append([3])
                    else:
                        path_pt.append([sg[0]] + [v * w - (bx.x if i % 2 == 0 else bx.y) for i, v in enumerate(sg[1:])])
            shapes.append(StyledShape(
                id=s.id, box=bx, z=s.z, geometry=s.geometry.value, fill=s.fill, stroke=s.stroke,
                stroke_width_pt=(s.stroke_width * w) if s.stroke_width else None,
                corner_radius_pt=(s.corner_radius * w) if s.corner_radius else None, path=path_pt,
            ))
        tables = [_table(t, el, pl, lines, w, c, subs, same, style_counter, style_role, color_counter, doc_fonts) for t in pl.tables]
        if el.production_line.value == "image":
            tables = _lift_tables(tables, [*shapes, *images, *vectors])
        bg = el.background
        pages.append(
            StyledPage(
                page_index=spec.page_index, width_pt=w, height_pt=h,
                background_color=bg.color if (bg.color and bg.color.hex != "FFFFFF") else None, background_image=bg.image,
                text_boxes=text_boxes, images=images, shapes=shapes, reading_order=pl.reading_order, tables=tables, vectors=vectors,
            )
        )
        notes.extend(f"第 {spec.page_index + 1} 頁：{n}" for n in el.notes)

    # ---------- s5.styles ----------
    styles: list[Style] = []
    sig_to_id: dict[tuple, str] = {}
    used_names: Counter = Counter()
    for n, (sig, count) in enumerate(style_counter.most_common(), start=1):
        family, size, bold, italic, hexcolor = sig
        role = style_role.get(sig, Role.UNKNOWN)
        base = _ROLE_NAMES.get(role, "文字")
        used_names[base] += 1
        name = base if used_names[base] == 1 else f"{base} {used_names[base]}"
        sid = f"S{n}"
        sig_to_id[sig] = sid
        styles.append(Style(id=sid, name=name, font_family=family, size_pt=size, bold=bold, italic=italic, color=Color(r=int(hexcolor[0:2], 16), g=int(hexcolor[2:4], 16), b=int(hexcolor[4:6], 16)), role=role, usage_count=count))
    pages = [_tag_styles(p, sig_to_id) for p in pages]
    theme = [Color(r=int(hx[0:2], 16), g=int(hx[2:4], 16), b=int(hx[4:6], 16)) for hx, _ in color_counter.most_common(6)]

    masters = _masters(layout, pages)
    if masters:
        notes.append(f"有 {sum(len(m.member_ids) for m in masters)} 個元素在每一頁都出現在相同位置，已放到母片上。")
    styled = StyledDoc(target_mode=target_mode, source_app=source_app, pages=pages, styles=styles, theme_colors=theme, notes=notes, masters=masters)
    # ---------- s5.output_size ----------
    # 先縮放再套用使用者的修正：使用者看到、修正的是輸出尺寸上的值（例如字級），不能再被縮放一次
    if doc.intent.target_size is not None:
        ts = doc.intent.target_size
        styled = fit_to_size(styled, to_pt(ts.width, ts.unit), to_pt(ts.height, ts.unit), c["box_width_slack_pt"])
    return _apply_corrections(styled, corrections, subs, units_of)


# ---------- s5.output_size：輸出尺寸 ----------

_SAME_SIZE_PT = 0.01  # 目標尺寸與原始尺寸相差不到這麼多（pt）就視為同一尺寸，不縮放


class PageScale:
    """一頁的等比例縮放：原始頁面座標（pt，原點左上）→ 輸出頁面座標。x' = ox + s·x，y' = oy + s·y；長度 × s。

    唯一的例外是會換行的文字框的寬：s5.box 為了目標軟體多留的餘裕（settings.box_width_slack_pt）是固定的 pt 數，
    各輸出器斷行時也是扣掉這個固定值，所以只縮放「文字本身的寬」，餘裕照原值加回去；
    字級四捨五入到 0.01 pt 時若比照比例的值大一點點，文字本身的寬也跟著放大同樣的比例（否則貼齊框寬的最長一行會被折到下一行）。"""

    def __init__(self, s: float, ox: float, oy: float, slack: float = 0.0):
        self.s, self.ox, self.oy, self.slack = s, ox, oy, slack

    def same_as(self, other: "PageScale") -> bool:
        return abs(self.s - other.s) <= 1e-9 and abs(self.ox - other.ox) <= 1e-6 and abs(self.oy - other.oy) <= 1e-6

    # ---- 基本量
    def length(self, v: float) -> float:
        return v * self.s

    def opt(self, v: float | None) -> float | None:
        return None if v is None else v * self.s

    def font_size(self, v: float) -> float:
        return round(v * self.s, 2)  # 字級：照比例的精確值，四捨五入到 0.01 pt，不吸附

    def metric(self, v: float) -> float:
        return round(v * self.s, 2)  # 段落與儲存格的設定值（段距、縮排、邊距、固定行距）

    def box(self, b: Box) -> Box:
        return b.model_copy(update={"x": self.ox + b.x * self.s, "y": self.oy + b.y * self.s, "w": b.w * self.s, "h": b.h * self.s})

    def path(self, segments: list[list[float]]) -> list[list[float]]:
        """路徑座標相對於框左上角：只要乘上比例（種類代碼不動）。"""
        return [[sg[0]] + [v * self.s for v in sg[1:]] for sg in segments]

    # ---- 文字
    def run(self, r: StyledRun) -> StyledRun:
        size = r.size_pt.model_copy(update={"value": self.font_size(r.size_pt.value), "error": self.opt(r.size_pt.error)})
        return r.model_copy(update={"size_pt": size})

    def paragraph(self, p: StyledParagraph) -> StyledParagraph:
        spacing = p.line_spacing
        if spacing is not None and spacing.value.mode == LineSpacingMode.EXACT:
            spacing = spacing.model_copy(update={"value": spacing.value.model_copy(update={"value": self.metric(spacing.value.value)}), "error": self.opt(spacing.error)})
        return p.model_copy(update={
            "runs": [self.run(r) for r in p.runs], "line_spacing": spacing, "space_before_pt": self.metric(p.space_before_pt),
            "space_after_pt": self.metric(p.space_after_pt), "first_line_indent_pt": self.metric(p.first_line_indent_pt),
        })

    def text_box(self, tb: StyledTextBox) -> StyledTextBox:
        fb = None if tb.first_baseline_pt is None else round(tb.first_baseline_pt * self.s, 3)
        box = self.box(tb.box)
        if tb.wrap and tb.paragraphs:
            align = tb.paragraphs[0].align
            k = 0.0 if align in (Align.LEFT, Align.JUSTIFY) else (1.0 if align == Align.RIGHT else 0.5)  # 依對齊方式錨定（同 s5.box）
            natural = max(tb.box.w - self.slack, 0.0)
            sizes = [r.size_pt.value for p in tb.paragraphs for r in p.runs if r.size_pt.value > 0]
            grow = max([1.0] + [self.font_size(v) / (v * self.s) for v in sizes])  # 字級進位造成的放大
            width = natural * self.s * grow
            # 原本的框 = 文字本身的框往對齊的反方向加寬 slack；縮放後保持同樣的關係
            x = self.ox + (tb.box.x + k * self.slack) * self.s - k * (width - natural * self.s) - k * self.slack
            box = box.model_copy(update={"x": x, "w": width + self.slack})
        return tb.model_copy(update={"box": box, "paragraphs": [self.paragraph(p) for p in tb.paragraphs], "first_baseline_pt": fb})

    # ---- 圖片、形狀、向量圖
    def image(self, im: StyledImage) -> StyledImage:
        return im.model_copy(update={"box": self.box(im.box)})

    def shape(self, sh: StyledShape) -> StyledShape:
        # 線段的 rotation 是方向旗標（0 左上到右下、1 左下到右上），不是角度：照原樣保留
        return sh.model_copy(update={
            "box": self.box(sh.box), "stroke_width_pt": self.opt(sh.stroke_width_pt), "corner_radius_pt": self.opt(sh.corner_radius_pt), "path": self.path(sh.path),
        })

    def vector_path(self, vp: StyledVectorPath) -> StyledVectorPath:
        gradient = vp.gradient
        if gradient is not None:  # linear [x0, y0, x1, y1]、radial [cx, cy, r]：都相對於框左上角，全部乘上比例
            gradient = gradient.model_copy(update={"coords": [v * self.s for v in gradient.coords]})
        prim = vp.primitive
        if prim is not None:
            prim = prim.model_copy(update={
                "cx": prim.cx * self.s, "cy": prim.cy * self.s, "w": prim.w * self.s, "h": prim.h * self.s,
                "corner_radius": prim.corner_radius * self.s, "points": [[v * self.s for v in pt] for pt in prim.points],
            })
        return vp.model_copy(update={"path": self.path(vp.path), "gradient": gradient, "primitive": prim, "stroke_width_pt": self.opt(vp.stroke_width_pt)})

    def vector(self, v: StyledVector) -> StyledVector:
        return v.model_copy(update={"box": self.box(v.box), "paths": [self.vector_path(vp) for vp in v.paths]})

    # ---- 表格
    def cell(self, c):
        borders = [None if b is None else b.model_copy(update={"width_pt": b.width_pt * self.s}) for b in c.borders]
        return c.model_copy(update={"paragraphs": [self.paragraph(p) for p in c.paragraphs], "borders": borders, "margins_pt": [self.metric(m) for m in c.margins_pt]})

    def table(self, t):
        return t.model_copy(update={
            "box": self.box(t.box), "col_widths_pt": [w * self.s for w in t.col_widths_pt], "row_heights_pt": [h * self.s for h in t.row_heights_pt],
            "cells": [self.cell(c) for c in t.cells],
        })

    # ---- 整頁
    def page(self, p: StyledPage, width: float, height: float) -> StyledPage:
        """整頁換到輸出尺寸。底色由各輸出器畫滿整頁（留白處也是底色）；底圖只屬於原始內容，
        各輸出器卻都把 background_image 畫滿整頁，所以改成一張放在原始內容範圍（placement）、在最底層的圖片。"""
        placement = Box(x=self.ox, y=self.oy, w=p.width_pt * self.s, h=p.height_pt * self.s)
        images = [self.image(im) for im in p.images]
        bg_image = p.background_image
        if bg_image is not None:
            zs = [x.z for x in [*p.text_boxes, *p.images, *p.shapes, *p.tables, *p.vectors]]
            images.insert(0, StyledImage(id=f"p{p.page_index + 1:03d}-background", box=placement, z=min(zs, default=0) - 1, image=bg_image))
            bg_image = None
        return p.model_copy(update={
            "width_pt": width, "height_pt": height, "background_image": bg_image, "placement": placement,
            "text_boxes": [self.text_box(tb) for tb in p.text_boxes], "images": images, "shapes": [self.shape(s) for s in p.shapes],
            "tables": [self.table(t) for t in p.tables], "vectors": [self.vector(v) for v in p.vectors],
        })

    def master(self, m):
        return m.model_copy(update={"text_boxes": [self.text_box(tb) for tb in m.text_boxes], "images": [self.image(im) for im in m.images], "shapes": [self.shape(s) for s in m.shapes]})


def page_scale(width: float, height: float, target_w: float, target_h: float, slack: float = 0.0) -> PageScale | None:
    """放得進目標頁面的最大等比例縮放，並置中。目標與原始尺寸相同時回傳 None（不縮放）。"""
    if abs(width - target_w) <= _SAME_SIZE_PT and abs(height - target_h) <= _SAME_SIZE_PT:
        return None
    s = min(target_w / width, target_h / height)
    return PageScale(s, (target_w - width * s) / 2, (target_h - height * s) / 2, slack)


def _mm(pt: float) -> str:
    return f"{pt * 25.4 / 72:.1f}"


def fit_to_size(doc: StyledDoc, target_w: float, target_h: float, slack: float = 0.0) -> StyledDoc:
    """s5.output_size：把每一頁等比例縮放到放得進 target_w × target_h（pt）的最大比例並置中。
    所有位置、大小、字級、段落設定、表格、圖片、形狀、向量圖、母片一起縮放；placement 記原始內容在輸出頁面上的位置。
    樣式表依縮放後的字級重建（各頁比例不同時，同一個原始樣式會變成不同字級）。"""
    if target_w <= 0 or target_h <= 0:
        return doc
    scales: dict[int, PageScale | None] = {}
    pages = []
    notes = list(doc.notes)
    described: list[str] = []
    for p in doc.pages:
        sc = page_scale(p.width_pt, p.height_pt, target_w, target_h, slack)
        scales[p.page_index] = sc
        if sc is None:
            pages.append(p.model_copy(update={"width_pt": target_w, "height_pt": target_h, "placement": None}))
            described.append(f"原始尺寸 {_mm(p.width_pt)} × {_mm(p.height_pt)} mm 已是輸出尺寸，不縮放")
            continue
        page = sc.page(p, target_w, target_h)
        pages.append(page)
        pl = page.placement
        gap_x, gap_y = pl.x, pl.y
        if gap_x > 0.005 and gap_y > 0.005:
            margin = f"左右各留白 {_mm(gap_x)} mm、上下各留白 {_mm(gap_y)} mm"
        elif gap_x > 0.005:
            margin = f"左右各留白 {_mm(gap_x)} mm"
        elif gap_y > 0.005:
            margin = f"上下各留白 {_mm(gap_y)} mm"
        else:
            margin = "長寬比相同，沒有留白"
        bg = "；原本的整頁底圖只放在原始內容的範圍，留白處用頁面底色" if p.background_image is not None else ("；留白處用頁面底色" if p.background_color is not None else "；留白處是白色")
        described.append(
            f"原始尺寸 {_mm(p.width_pt)} × {_mm(p.height_pt)} mm，輸出尺寸 {_mm(target_w)} × {_mm(target_h)} mm，"
            f"整頁等比例縮放為 {sc.s * 100:.1f}%（文字、圖片、表格、形狀一起縮放，字級照比例不取整）並置中，{margin}{bg}"
        )
    if len(set(described)) == 1:
        notes.append("輸出尺寸：" + described[0] + "。")
    else:
        notes += [f"輸出尺寸（第 {p.page_index + 1} 頁）：{d}。" for p, d in zip(doc.pages, described)]
    masters = []
    for m in doc.masters:
        own = [scales.get(i) for i in m.page_indexes]
        first = own[0] if own else None
        if all((a is None and first is None) or (a is not None and first is not None and a.same_as(first)) for a in own):
            masters.append(m if first is None else first.master(m))
        else:  # 各頁縮放比例不同：同一個母片放不進每一頁，改回各頁各畫一次
            notes.append(f"母片 {m.id} 所在的各頁縮放比例不同，改成在各頁各畫一次（改一處不會連動其他頁）。")
    styles, sig_to_id = _style_table(pages)
    pages = [_tag_styles(p, sig_to_id) for p in pages]
    return doc.model_copy(update={"pages": pages, "masters": masters, "styles": styles, "notes": notes})


def _style_table(pages: list[StyledPage]) -> tuple[list[Style], dict[tuple, str]]:
    """依（縮放後的）各頁重建樣式表，算法與 run() 裡的 s5.styles 相同；樣式名稱的角色沿用原本的歸類。"""
    counter: Counter = Counter()
    role_of: dict[tuple, Role] = {}

    def add(runs, role) -> None:
        for r in runs:
            sig = (r.font.family.value, r.size_pt.value, r.bold, r.italic, r.color.hex)
            counter[sig] += len(r.text)
            role_of.setdefault(sig, role)

    for p in pages:
        for tb in p.text_boxes:
            for sp in tb.paragraphs:
                add(sp.runs, sp.role)
        for t in p.tables:
            for cell in t.cells:
                for sp in cell.paragraphs:
                    add(sp.runs, Role.BODY)
    styles: list[Style] = []
    sig_to_id: dict[tuple, str] = {}
    used: Counter = Counter()
    for n, (sig, count) in enumerate(counter.most_common(), start=1):
        family, size, bold, italic, hexcolor = sig
        role = role_of.get(sig, Role.UNKNOWN)
        base = _ROLE_NAMES.get(role, "文字")
        used[base] += 1
        sid = f"S{n}"
        sig_to_id[sig] = sid
        styles.append(Style(id=sid, name=base if used[base] == 1 else f"{base} {used[base]}", font_family=family, size_pt=size, bold=bold, italic=italic,
                            color=Color(r=int(hexcolor[0:2], 16), g=int(hexcolor[2:4], 16), b=int(hexcolor[4:6], 16)), role=role, usage_count=count))
    return styles, sig_to_id


# ---------- s5.masters ----------


def _masters(layout: Layout, pages: list[StyledPage]):
    """④的母片候選 → 母片。只收「每一頁都有」的候選（簡報的版面配置會套用到所有頁）；
    文字只收單獨成框的（例如頁尾文字），框裡還有其他內容的不收。"""
    from ..artifacts import StyledMaster

    n = len(pages)
    if n < 2 or not layout.master_candidates:
        return []
    line_box: dict[str, str] = {}
    for pl in layout.pages:
        pars = {p.id: p for p in pl.paragraphs}
        for b in pl.text_boxes:
            ids = [lid for pid in b.paragraph_ids for lid in pars[pid].line_ids]
            if len(ids) == 1:
                line_box[ids[0]] = b.id
    tbs, ims, shs, members = [], [], [], []
    for cand in layout.master_candidates:
        if sorted(set(cand.page_indexes)) != list(range(n)) or len(cand.element_ids) != n:
            continue
        first_page = pages[cand.page_indexes[0]]
        eid0 = cand.element_ids[0]
        ids = [line_box.get(e, e) for e in cand.element_ids]
        tb = next((t for t in first_page.text_boxes if t.id == ids[0]), None)
        im = next((i for i in first_page.images if i.id == eid0), None)
        sh = next((x for x in first_page.shapes if x.id == eid0), None)
        if tb is not None:
            tbs.append(tb)
        elif im is not None:
            ims.append(im)
        elif sh is not None:
            shs.append(sh)
        else:
            continue
        members += ids
    if not members:
        return []
    return [StyledMaster(id="master-1", text_boxes=tbs, images=ims, shapes=shs, member_ids=members, page_indexes=list(range(n)))]


# ---------- s5.tables ----------

_NUM = re.compile(r"^\s*([-+(]?)\s*([$€£¥＄NT]*)\s*([\d,，]*\d(?:[.．]\d+)?)\s*(%|％)?\s*\)?\s*$")


def infer_number(text: str) -> tuple[float, str] | None:
    """「1,250」→（1250, "#,##0"）；「61%」→（0.61, "0%"）；「$25」→（25, "$#,##0"）；「(3.5)」→（-3.5, "#,##0.0;(#,##0.0)"）。"""
    m = _NUM.match(text)
    if not m:
        return None
    sign, cur, digits, pct = m.groups()
    raw = digits.replace("，", ",").replace("．", ".")
    if "," in raw and not re.fullmatch(r"\d{1,3}(,\d{3})+(\.\d+)?", raw):
        return None  # 逗號位置不像千分位（可能是清單或日期）
    value = float(raw.replace(",", ""))
    decimals = len(raw.split(".")[1]) if "." in raw else 0
    body = ("#,##0" if "," in raw else "0") + ("." + "0" * decimals if decimals else "")
    neg = sign in ("-", "(")
    if pct:
        value /= 100.0
        fmt = ("0" + ("." + "0" * decimals if decimals else "")) + "%"
    else:
        fmt = body
    if cur:
        sym = "$" if cur in ("$", "＄") else ("NT$" if "NT" in cur else cur)
        fmt = f'"{sym}"{fmt}' if sym not in ("$",) else f"${fmt}"
    if sign == "(":
        fmt = f"{fmt};({fmt})"
    return (-value if neg else value), fmt


def _lift_tables(tables: list, items: list) -> list:
    """量測產線（照片、截圖、掃描）：表格的圖層提到整個落在表格範圍內的形狀、圖片之上。
    ③ 把表格放在最底下那條格線的圖層，表格裡另外找到的色塊與陰影圖片（斑馬紋、翻拍的陰影）圖層比它高；
    表格的字跟著表格一起畫，就被這些色塊蓋住（實測：摺痕照片的中文表格 74% 的字看不到、斑馬紋截圖 50%）。
    九成以上落在表格範圍裡的形狀與圖片是表格的底色、陰影或格子裡的圖，該在表格的字下面；表格自己的格線畫在它們上面也和原圖一樣。
    原生 PDF 的圖層照來源檔，不在這裡改。"""
    out = []
    for t in tables:
        x0, y0, x1, y1 = t.box.x, t.box.y, t.box.x + t.box.w, t.box.y + t.box.h
        top = t.z
        for it in items:
            b = it.box
            fx = (min(x1, b.x + b.w) - max(x0, b.x)) / b.w if b.w > 1e-6 else float(x0 - 0.5 <= b.x <= x1 + 0.5)
            fy = (min(y1, b.y + b.h) - max(y0, b.y)) / b.h if b.h > 1e-6 else float(y0 - 0.5 <= b.y <= y1 + 0.5)
            if fx > 0 and fy > 0 and fx * fy >= 0.9 and it.z >= top:
                top = it.z + 1
        out.append(t if top == t.z else t.model_copy(update={"z": top}))
    return out


def _table(t, el: ElementList, pl, lines: dict, w: float, c: dict, subs: dict, same: bool, style_counter, style_role, color_counter, doc_fonts=None):
    """④的表格結構 → 成品表格：欄寬、列高、儲存格的段落、底色、框線、邊距、垂直對齊、數字格式。"""
    from ..artifacts import Border, StyledCell, StyledTable

    region = next((r for r in el.table_regions if r.id == t.region_id), None)
    pars = {p.id: p for p in pl.paragraphs}
    xs, ys = t.col_lines, t.row_lines
    tol = 0.004
    seg = region.segments if region else []
    color = (region.line_color if region and region.line_color else None) or Color(r=0, g=0, b=0)
    # 量不到框線粗細時用 0.5 pt，但這是「基準頁寬下」的 0.5 pt（見 run 的 _page_ref_pt_w）：使用者把頁面設大設小，
    # 框線要跟著字一起縮放；固定 0.5 pt 時頁面設大框線就相對變細，換回同一個比例後，輸出的樣子只因頁面大小就不同
    # （實測：A4 照片 SVG 頁寬 1 倍與 1.18 倍，換成同樣像素後表格區域差 1510 個像素；改成跟著縮放後差 46 個像素）。
    # 沒改尺寸時就是 0.5 pt。最細 table_border_min_pt（0.25 pt，Word 框線最細也是這麼多：sz 2）：太細的線印出來或在螢幕上幾乎看不見
    # （審查實測：以前用「影像當 96 dpi」換算，300 dpi 的掃描在原尺寸就縮成 0.16 pt）。
    ref_w = float((doc_fonts or {}).get("_page_ref_pt_w", 0.0) or 0.0)
    width_pt = (region.line_width * w) if region and region.line_width else _default_border_pt(w, ref_w, c)
    # 量測產線：整張表的字級、字型、粗細一起定案（表頭一組、內文一組）。
    # 同一張表的格子幾乎都用同一套字；只在單一段落裡投票，一格一格會各自量出不同的字級與字型（實測：翻拍課表第一欄的格子量出 11、13、15 pt 與五種字型）
    by_group: dict[bool, list[TextLine]] = {}
    for cl in t.cells:
        for pid in cl.paragraph_ids:
            by_group.setdefault(bool(cl.header), []).extend(lines[i] for i in pars[pid].line_ids)
    settled: dict = {}
    decisions: dict = {}  # 判斷點的判斷（id(段) → [s5.font, s5.bold]），逐格取用時 commit
    for g_lines in by_group.values():
        settled.update(_settle(g_lines, w, c, doc_fonts or {}, decisions))
    cells = []
    for cl in t.cells:
        l, top, r, b = cl.quad.bbox
        sps: list[StyledParagraph] = []
        cell_lines = []
        par_src: list[tuple[list[TextLine], list[str], float | None]] = []
        for pid in cl.paragraph_ids:
            p = pars[pid]
            p_lines = [lines[i] for i in p.line_ids]
            cell_lines += p_lines
            runs = _runs(p_lines, p.joiners, w, c, subs, doc_fonts, settled=settled, decisions=decisions)
            par_src.append((p_lines, p.joiners, p.line_pitch))
            sps.append(StyledParagraph(id=p.id, runs=runs, align=p.alignment.value, role=Role.BODY, source_line_count=len(p.line_ids)))
        if cell_lines:
            tl, tt = min(ln.quad.bbox[0] for ln in cell_lines), min(ln.quad.bbox[1] for ln in cell_lines)
            tr, tb = max(ln.quad.bbox[2] for ln in cell_lines), max(ln.quad.bbox[3] for ln in cell_lines)
            gap_t, gap_b, gap_l, gap_r = (tt - top) * w, (b - tb) * w, (tl - l) * w, (r - tr) * w
            if gap_t > 0 and gap_b > 0 and abs(gap_t - gap_b) <= 0.3 * (gap_t + gap_b) and (b - top) > 1.6 * (tb - tt):
                v_align = "middle"
            elif gap_b < 0.5 * gap_t:
                v_align = "bottom"
            else:
                v_align = "top"
            # 對齊的那一邊用量到的距離；另一邊不超過兩邊較小的距離：原圖最長的一行一定放得下（否則靠左的字貼近右框線時會被擠到下一行）
            side = max(0.0, min(gap_l, gap_r))
            align0 = sps[0].align if sps else Align.LEFT
            margins = [
                max(0.0, gap_t) if v_align == "top" else 0.0, max(0.0, gap_r) if align0 == Align.RIGHT else side,
                max(0.0, gap_b) if v_align == "bottom" else 0.0, side if align0 in (Align.CENTER, Align.RIGHT) else max(0.0, gap_l),
            ]
            inner_w = (r - l) * w - margins[1] - margins[3]
            sps = [_fit_cell_paragraph(sp, src[0], src[1], inner_w, w, c) for sp, src in zip(sps, par_src)]
            sps = _fit_cell_height(sps, par_src, (b - top) * w - margins[0] - margins[2], w, c)
            if v_align == "top" and not any(r.font_size.source == Provenance.EXACT for ln in cell_lines for r in ln.runs):
                m = _top_margin_from_baseline(sps[0], par_src[0][0][0], top * w, b * w, w)
                margins[0] = margins[0] if m is None else m
            elif v_align == "bottom" and not any(r.font_size.source == Provenance.EXACT for ln in cell_lines for r in ln.runs):
                # 靠下對齊、量到的基線離格子下緣比字型下緣還近：輸出器排不到那麼低（邊距不能是負的），整行字會被抬高
                # （無框表格的最後一列，列的下緣就是字框的下緣；實測截圖表格最後一列 Loma 14 pt 的字比原圖高 3.7 pt）。
                # 改成靠上對齊、上邊距由第一行基線推回，字落在原圖的基線上。下邊距夠的格子照舊（不換算：傾斜翻拍的基線量不準，
                # 全部換算時 8 張合成照片裡 2 張分數下降、最多 0.05，沒有一張上升）。
                # 無框表格沒有格線會混進文字框，最後一列的列界又常常切在字的下伸筆畫上，文字框超出格子不代表基線量錯，不做這項檢查。
                ruled = bool(t.ruled)
                need = _bottom_margin_from_baseline(sps[-1], par_src[-1][0][-1], top * w, b * w, w, check_box=ruled)
                if need is not None and need < -0.5:
                    m = _top_margin_from_baseline(sps[0], par_src[0][0][0], top * w, b * w, w, check_box=ruled)
                    if m is not None:
                        v_align, margins[0], margins[2] = "top", m, 0.0
            margins = _cell_wrap_room(sps, margins, c)
        else:
            v_align, margins = "top", [0.0, 0.0, 0.0, 0.0]
        for k, (sp, (p_lines, _, pitch)) in enumerate(zip(sps, par_src)):
            sps[k] = sp.model_copy(update={"line_spacing": _line_spacing(p_lines, pitch, sp.runs, w, c, same, (doc_fonts or {}).get("_page_px_w", 0.0))})
            for rn in sp.runs:
                sig = (rn.font.family.value, rn.size_pt.value, rn.bold, rn.italic, rn.color.hex)
                style_counter[sig] += len(rn.text)
                style_role.setdefault(sig, Role.BODY)
                color_counter[rn.color.hex] += len(rn.text)
        fill = None
        if region:
            for fq, fc in region.cell_fills:
                fl, ft, fr, fb = fq.bbox
                if fl - tol <= cl.quad.center.x <= fr + tol and ft - tol <= cl.quad.center.y <= fb + tol:
                    fill = fc
        edges = [
            _covered_edge(seg, False, top, l, r, tol), _covered_edge(seg, True, r, top, b, tol),
            _covered_edge(seg, False, b, l, r, tol), _covered_edge(seg, True, l, top, b, tol),
        ]
        borders = [Border(color=color, width_pt=width_pt) if e else None for e in edges]
        text = "".join(rn.text for sp in sps for rn in sp.runs).strip()
        num = infer_number(text) if text and len(sps) == 1 else None
        cells.append(StyledCell(
            row=cl.row, col=cl.col, row_span=cl.row_span, col_span=cl.col_span, paragraphs=sps, fill=fill, borders=borders,
            v_align=v_align, margins_pt=[round(v, 2) for v in margins], header=cl.header,
            value=num[0] if num else None, number_format=num[1] if num else None,
        ))
    cells = _formula_candidates(cells)
    return StyledTable(
        id=t.id, box=_box(t.quad, w), z=t.z, col_widths_pt=[(b - a) * w for a, b in zip(xs, xs[1:])],
        row_heights_pt=[(b - a) * w for a, b in zip(ys, ys[1:])], cells=cells, header_rows=t.header_rows,
    )


_ASC_CACHE: dict[str, tuple[float, float] | None] = {}


def _font_extent(family: str) -> tuple[float, float] | None:
    """字型的 hhea 上緣與下緣（字身的比例，下緣為正）；字型檔由 mortise.tools.fontfind 找。找不到回傳 None。"""
    if family not in _ASC_CACHE:
        val = None
        try:
            from fontTools.ttLib import TTFont

            from ..tools import fontfind

            found = fontfind.find_file(family)
            if found is not None:
                ft = TTFont(found[0], fontNumber=found[1], lazy=True)
                upm = float(ft["head"].unitsPerEm)
                val = (ft["hhea"].ascent / upm, abs(ft["hhea"].descent) / upm)
        except Exception:
            val = None
        _ASC_CACHE[family] = val
    return _ASC_CACHE[family]


def _top_margin_from_baseline(sp: StyledParagraph, line: TextLine, top_pt: float, bottom_pt: float, w: float, check_box: bool = True) -> float | None:
    """量測產線、靠上對齊的儲存格，上邊距改由量到的第一行基線推回：
    輸出器把第一行的基線放在「上邊距 + 字型上緣 × 字級」，上緣因字型而異：同樣 14 pt，Loma 的上緣比 Liberation Sans 高 3.4 pt（1.149 對 0.905 個字身）。
    照文字框邊緣量的邊距，字型一換，整行字就上下移（實測：截圖表格的格子改用正確的 Liberation Sans 後，字比原圖高約 4 pt）。
    改成「基線位置 − 這個字型的上緣」，換什麼字型基線都落在原圖的位置。量不到字型回傳 None（沿用原本的邊距）。
    這一行的文字框超出格子上下緣（超過 0.5 pt 的取整誤差）時也回傳 None：框裡含了格線或別列的筆畫，量到的基線不可靠
    （實測：傾斜 2° 的翻拍文件，「營收（萬元）」的框往下多含了格線，框高 27 pt、量到的基線落在列的下緣，字被往下推 4.8 pt）。
    靠下對齊一般不換算：同樣做法用在靠下對齊（基線 + 字型下緣）時，8 張合成照片裡 2 張分數下降、1 張上升，合計是退步；
    只有要「負的下邊距」才放得到基線的格子改成靠上對齊、用這裡推回的上邊距（見 _table）。
    check_box=False：不檢查文字框是否超出格子（無框表格沒有格線會混進文字框）。"""
    if not sp.runs:
        return None
    if check_box and (line.quad.bbox[1] * w < top_pt - 0.5 or line.quad.bbox[3] * w > bottom_pt + 0.5):
        return None
    size = max(rn.size_pt.value for rn in sp.runs)
    ext = _font_extent(sp.runs[0].font.family.value) or _font_extent(sp.runs[0].font.verification_family)
    if ext is None or size <= 0:
        return None
    base = (line.baseline[0].y + line.baseline[1].y) / 2 * w
    return max(0.0, base - ext[0] * size - top_pt)


def _bottom_margin_from_baseline(sp: StyledParagraph, line: TextLine, top_pt: float, bottom_pt: float, w: float, check_box: bool = True) -> float | None:
    """_top_margin_from_baseline 的靠下對齊版：要讓最後一行落在量到的基線上，下邊距該是多少（格子下緣 − 基線 − 字型下緣 × 字級；可能是負的）。
    輸出器把最後一行的基線放在「格子下緣 − 下邊距 − 字型下緣 × 字級」；照文字框下緣量的邊距，沒有下伸筆畫的字（Homework、16:00）
    框底就是基線，字會被抬高一個字型下緣（實測：截圖表格最後一列，Loma 的下緣 0.44 em，14 pt 的字比原圖高 3.7 pt）。
    文字框超出格子、量不到字型時回傳 None。"""
    if not sp.runs:
        return None
    if check_box and (line.quad.bbox[1] * w < top_pt - 0.5 or line.quad.bbox[3] * w > bottom_pt + 0.5):
        return None
    size = max(rn.size_pt.value for rn in sp.runs)
    ext = _font_extent(sp.runs[-1].font.family.value) or _font_extent(sp.runs[-1].font.verification_family)
    if ext is None or size <= 0:
        return None
    base = (line.baseline[0].y + line.baseline[1].y) / 2 * w
    return bottom_pt - base - ext[1] * size


def _line_widths(sp: StyledParagraph, p_lines: list[TextLine], joiners: list[str]) -> list[float] | None:
    """成品段落照原圖的每一行切開，各行用成品的字型、字級排出來有多寬（pt）。量不到字型回傳 None。"""
    from ..exporters.docx_common import text_width_pt

    spans, pos = [], 0
    for i, ln in enumerate(p_lines):
        if i:
            pos += len(joiners[i - 1]) if i - 1 < len(joiners) else 0
        spans.append((pos, pos + len(ln.text)))
        pos += len(ln.text)
    out = [0.0] * len(spans)
    start = 0
    for rn in sp.runs:
        for k, (a, b) in enumerate(spans):
            lo, hi = max(a, start), min(b, start + len(rn.text))
            if hi <= lo:
                continue
            piece = rn.text[lo - start:hi - start]
            if hi == b:
                piece = piece.rstrip()  # 行尾空白不佔寬
            tw = text_width_pt(piece, rn.font.family.value, rn.size_pt.value, rn.bold)
            if tw is None:
                tw = text_width_pt(piece, rn.font.verification_family, rn.size_pt.value, rn.bold)
            if tw is None:
                return None
            out[k] += tw
        start += len(rn.text)
    return out


def _snap_down(v: float, c: dict) -> float:
    """儲存格縮小後的字級：往下吸附到半點格點（吸附後一樣放得進去），但最多只縮字級的 size_snap_max_rel（同 _snap_size）；
    超過就保留到 0.01 pt。以前最多縮一成：格點是固定的 pt，同一張照片頁面設大設小，被多縮掉的比例就不同
    （實測：A4 照片的表格字在原尺寸縮成 10.5 pt，頁寬 1.18 倍時是 12.5 pt，換回原尺寸是 10.59 pt，差 0.9%）。"""
    step = float(c["size_snap_step_pt"])
    snapped = int(v / step) * step
    return float(snapped) if v - snapped <= float(c.get("size_snap_max_rel", 0.1)) * v else round(v, 2)


def _cell_wrap_room(sps: list[StyledParagraph], margins: list[float], c: dict) -> list[float]:
    """格子裡都是單行的段落時，把「不決定字的位置」那一邊的左右邊距縮小 table_cell_wrap_room_em 個字高（最少縮到 0），
    給目標軟體的字寬差一點空間，單行的字才不會被折成兩行。

    為什麼：置中、靠右的格子，左右邊距是量到的「字到框線的距離」，可用寬度剛好等於原圖墨跡的寬，⑤又把字級縮到剛好放得下
    （_fit_cell_paragraph），所以字和可用寬度之間一點空間都沒有；LibreOffice 排 PowerPoint 表格時差 0.1 pt 就把「2.60」折成「2.6／0」，
    整列變高、下面每一列都往下移。差的是取整的零頭，所以同一張照片只因頁面大小不同就時折時不折
    （合成資料：價目表照片 PowerPoint 只在原尺寸不折，0.8、1.3、1.9 倍都折，分數 0.37 ↔ 0.25）。
    縮的是不決定位置的那一邊：靠左的格子縮右邊距、靠右的縮左邊距、置中的兩邊各縮一半（字仍在正中間），字的位置與字級都不變。
    原圖有兩行以上的段落不縮：多出來的寬度可能把下一行的字拉上來。用字高的比例，與頁面大小無關。"""
    room_em = float(c.get("table_cell_wrap_room_em", 0.25))
    texts = ["".join(r.text for r in sp.runs) for sp in sps if sp.runs]
    if room_em <= 0 or not texts or any(sp.source_line_count > 1 for sp in sps) or any("\n" in t for t in texts):
        return margins
    aligns = {sp.align for sp in sps if sp.runs}
    if len(aligns) != 1:
        return margins
    room = room_em * max(rn.size_pt.value for sp in sps for rn in sp.runs)
    align = aligns.pop()
    out = list(margins)
    if align == Align.RIGHT:
        out[3] = max(0.0, out[3] - room)
    elif align == Align.CENTER:
        cut = min(room / 2, out[1], out[3])
        out[1], out[3] = out[1] - cut, out[3] - cut
    else:
        out[1] = max(0.0, out[1] - room)
    return out


def _fit_cell_paragraph(sp: StyledParagraph, p_lines: list[TextLine], joiners: list[str], inner_w: float, w: float, c: dict) -> StyledParagraph:
    """量測產線的儲存格段落：照原圖斷行的每一行，用成品字型排出來不能比原圖那一行寬（容許 table_fit_width_tol 與 table_fit_slack_em），
    也不能超出格子的可用寬度；太寬就把整段的字級等比縮小（不放大）。

    為什麼：格子的寬是固定的，原圖的字一定排得進去；量出來的字級偏大（格線被算進文字框、頁面長寬比估錯、
    換了較寬的替代字型）時，輸出器只能多折一行，多出來的行就畫到下一列、和下一列的字疊在一起。
    水平方向的寬度不受這些誤差影響，拿原圖每一行的寬來約束字級。精確擷取（原生 PDF）的字級不動。"""
    if not sp.runs or not p_lines or any(r.font_size.source == Provenance.EXACT for ln in p_lines for r in ln.runs):
        return sp
    widths = _line_widths(sp, p_lines, joiners)
    if not widths:
        return sp
    tol = float(c.get("table_fit_width_tol", 0.05))
    slack_em = float(c.get("table_fit_slack_em", 0.3))
    size0 = max(rn.size_pt.value for rn in sp.runs)
    factor = 1.0
    for ln, tw in zip(p_lines, widths):
        if tw <= 0:
            continue
        if inner_w > 0:
            factor = min(factor, inner_w / tw)
        if sum(1 for ch in ln.text if ch.strip()) <= int(c.get("table_fit_min_chars", 3)):
            continue  # 只有一兩個字（列號「1」）：字框貼著筆畫、量不到字的左右留白，寬度不可靠，只要求放得進格子
        # 原圖的字框量的是筆畫的範圍，排版的寬是字的前進寬度：兩頭的字身留白、OCR 多認的一個空白（「1 ,480」）
        # 合計約 slack_em 個字寬，短字串不能因此被縮（實測：沒有這段餘裕時，翻拍文件的數字格從 14 pt 被縮成 11 pt）。
        # 縮放後的字級 s' 要滿足 tw·s'/s ≤ 原寬·(1+tol) + slack_em·s'
        room = tw - slack_em * size0
        if room > 0:
            factor = min(factor, ln.quad.width * w * (1.0 + tol) / room)
    if factor >= 0.995:
        return sp
    factor = max(factor, float(c.get("table_fit_min_scale", 0.5)))
    step = f"{NAME}.table_fit@{VERSION}"
    runs = []
    for rn in sp.runs:
        v = _snap_down(rn.size_pt.value * factor, c)
        size = measured(float(v), min(rn.size_pt.confidence, 0.6), Provenance.MEASURED, step, error=round(rn.size_pt.value - v, 3))
        runs.append(rn.model_copy(update={"size_pt": size}))
    return sp.model_copy(update={"runs": runs})


def _fit_cell_height(sps: list[StyledParagraph], par_src: list, inner_h: float, w: float, c: dict) -> list[StyledParagraph]:
    """量測產線的儲存格：所有段落疊起來的高度不能超過格子的可用高度，否則多出來的部分畫到上一列或下一列。
    量得到行距的段落（好幾行、或硬換行分出來的段落）照原圖的行距，高度固定；其餘單行段落的行高約字級 × font_line_height，
    超出時只把這些段落的字級等比縮小（不放大，最多縮到 table_fit_min_scale）。
    例：翻拍課表陰影裡 OCR 把兩三行併成一行、量出 38 pt 的字（寬度約束後還有 22 pt），和另外兩行一起疊在 54 pt 高的格子裡，
    靠下對齊時上面那一行被推過上框線。"""
    if inner_h <= 0 or not sps:
        return sps
    lh = float(c.get("font_line_height", 1.2))
    fixed, scalable = 0.0, 0.0
    flex: list[int] = []
    for k, (sp, (p_lines, _, pitch)) in enumerate(zip(sps, par_src)):
        if not sp.runs:
            continue
        size = max(rn.size_pt.value for rn in sp.runs)
        if pitch is not None:
            fixed += pitch * w * len(p_lines)
        elif any(r.font_size.source == Provenance.EXACT for ln in p_lines for r in ln.runs):
            fixed += size * lh * len(p_lines)
        else:
            scalable += size * lh * len(p_lines)
            flex.append(k)
    if not flex or fixed + scalable <= inner_h or inner_h - fixed <= 0:
        return sps
    factor = max((inner_h - fixed) / scalable, float(c.get("table_fit_min_scale", 0.5)))
    step = f"{NAME}.table_fit@{VERSION}"
    out = list(sps)
    for k in flex:
        runs = []
        for rn in out[k].runs:
            v = _snap_down(rn.size_pt.value * factor, c)
            runs.append(rn.model_copy(update={"size_pt": measured(float(v), min(rn.size_pt.confidence, 0.6), Provenance.MEASURED, step, error=round(rn.size_pt.value - v, 3))}))
        out[k] = out[k].model_copy(update={"runs": runs})
    return out


_TOTAL_WORDS = ("合計", "總計", "小計", "總和", "共計", "total", "sum", "subtotal")


def _col_letter(c: int) -> str:
    out = ""
    c += 1
    while c:
        c, r = divmod(c - 1, 26)
        out = chr(65 + r) + out
    return out


def _formula_candidates(cells):
    """s5.formula：數值儲存格若等於正上方（或正左方）連續兩格以上數值的總和，推論為 =SUM(...)。
    只當候選（formula_candidate）；使用者確認後才寫成公式，未確認的 Excel 輸出純數值。
    容差是顯示位數的一半（1,250 與 1,249.6 不算相等）；同列有「合計」「Total」之類的字時才收列方向的加總。"""
    by_pos = {(c.row, c.col): c for c in cells if c.row_span == 1 and c.col_span == 1}

    def decimals(c) -> int:
        f = c.number_format or ""
        body = f.split(";")[0]
        return len(body.split(".")[1].rstrip("%")) if "." in body else 0

    def label(r: int) -> str:
        first = by_pos.get((r, 0))
        return "".join(rn.text for p in first.paragraphs for rn in p.runs).lower() if first else ""

    out = []
    for c in cells:
        cand = None
        if c.value is not None and not c.header:
            tol = 0.5 * 10 ** (-decimals(c)) + 1e-9
            if "%" in (c.number_format or ""):
                tol /= 100
            for axis in ("col", "row"):
                run = []
                k = 1
                while True:
                    pos = (c.row - k, c.col) if axis == "col" else (c.row, c.col - k)
                    other = by_pos.get(pos)
                    if other is None or other.value is None or other.header:
                        break
                    run.append(other)
                    k += 1
                if len(run) < 2:
                    continue
                if axis == "row" and not any(wd in label(c.row) for wd in _TOTAL_WORDS):
                    continue
                if abs(sum(o.value for o in run) - c.value) <= tol:
                    if axis == "col":
                        cand = f"=SUM({_col_letter(c.col)}{c.row - len(run) + 1}:{_col_letter(c.col)}{c.row})"
                    else:
                        cand = f"=SUM({_col_letter(c.col - len(run))}{c.row + 1}:{_col_letter(c.col - 1)}{c.row + 1})"
                    break
        out.append(c.model_copy(update={"formula_candidate": cand}) if cand else c)
    return out


def _covered_edge(segments, vertical: bool, at: float, lo: float, hi: float, tol: float) -> bool:
    need, got = 0.6 * (hi - lo), 0.0
    for x0, y0, x1, y1 in segments:
        if vertical and abs(x0 - x1) <= tol and abs((x0 + x1) / 2 - at) <= tol:
            a, b = min(y0, y1), max(y0, y1)
        elif not vertical and abs(y0 - y1) <= tol and abs((y0 + y1) / 2 - at) <= tol:
            a, b = min(x0, x1), max(x0, x1)
        else:
            continue
        got += max(0.0, min(b, hi) - max(a, lo))
    return got >= need


# ---------- s5.font_size、s5.font ----------


def _snap_size(pt: float, c: dict, source: Measured, step: str, error_pt: float = 0.0, scale: float = 1.0) -> Measured:
    """字級吸附。精確擷取的值只容許極小的差距（37.2 pt 保留原值）；量測值的容差隨量測誤差放大
    （量不準的 18.06 ± 0.26 pt 吸到 18 pt）。先試整數，再試半點；都不符就不吸附。
    scale：使用者把頁面改成基準頁寬（②推定的頁寬）的幾倍（見 run 的 _snap_scale）。不是 1 時在「基準頁寬」的尺度吸附再乘回來：
    格點（整數、半點）是原本那份文件的字級，頁面整個放大縮小時字級跟著等比例，不該在新的尺度重新吸附
    （審查實測：原生 PDF 的 8.5 pt 放大 1.3 倍是 11.05，以前被 0.06 pt 的容差吸到 11 pt，換回來變成 8.46 pt）。"""
    if scale != 1.0 and scale > 0:
        base = _snap_size(pt / scale, c, source, step, error_pt / scale)
        if base.source not in (Provenance.SNAPPED, Provenance.EXACT) or abs(base.value - pt / scale) < 1e-9:
            return measured(round(pt, 3), source.confidence, source.source, step, error=error_pt or None)
        v = float(base.value) * scale
        return measured(round(v, 3), base.confidence, base.source, step, error=abs(v - pt))
    tol = c["size_snap_tolerance_pt"]
    if source.source != Provenance.EXACT:
        tol = max(tol, c.get("size_snap_sigma", 1.5) * max(error_pt, 0.0))
        # 量測值最多只吸附字級的這個比例：格點是固定的 pt，量測誤差卻跟著字級等比例；不設上限的話，
        # 大頁面上幾乎每個值都會被吸到整數（最多改 0.5 pt），小頁面上又幾乎都不吸附，同一張照片只因頁面大小不同，
        # 字級就差到 2～3%，行的長度、位置跟著變（實測：A4 照片 11.27 pt 的一段在原尺寸被吸到 11 pt，有一行被判成錯位）。
        # 上限只用比例、不再保底 size_snap_tolerance_pt（0.06 pt 是給精確擷取的浮點誤差用的；8.5 pt 的字它就是 0.7%）：
        # 這樣不論頁面放大縮小，吸附造成的字級差都不超過這個比例。
        tol = min(tol, c.get("size_snap_max_rel", 1.0) * pt)
    for grid in (1.0, c["size_snap_step_pt"]):
        snapped = round(pt / grid) * grid
        if abs(snapped - pt) <= tol:
            if abs(snapped - pt) < 1e-6 and source.source == Provenance.EXACT:
                return measured(float(snapped), 1.0, Provenance.EXACT, step)
            return measured(float(snapped), min(source.confidence, 0.95), Provenance.SNAPPED, step, error=abs(snapped - pt))
    return measured(round(pt, 3), source.confidence, source.source, step, error=error_pt or None)  # 不吸附：保留原值


def _font(run: TextRun, subs: dict[str, str], family: str | None = None, confidence: float | None = None) -> FontChoice:
    step = f"{NAME}.font@{VERSION}"
    if family is None:
        family = run.font_candidates[0].name if run.font_candidates else "unknown"
    if confidence is None:
        confidence = 1.0 if run.font_size.source == Provenance.EXACT else (run.font_candidates[0].score if run.font_candidates else 0.0)
    ea = has_cjk(run.text)
    vf, substituted = verification_font(family, subs, ea)
    return FontChoice(family=measured(family, float(confidence), run.font_size.source, step), verification_family=vf, is_substituted=substituted, east_asian=ea)


_SKIP_FONTS = ("Unifont",)  # 點陣後備字型，設計文件不會用；量測時常被誤選


def _candidates(r: TextRun, c: dict):
    skip = tuple(c.get("font_skip_prefixes", _SKIP_FONTS))
    return [fc for fc in r.font_candidates if not fc.name.startswith(skip)]


def _script(text: str) -> str:
    return "cjk" if has_cjk(text) else "latin"


def _lab(c: Color) -> tuple[float, float, float]:
    def lin(v: float) -> float:
        v /= 255.0
        return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4

    r, g, b = lin(c.r), lin(c.g), lin(c.b)
    x = (0.4124 * r + 0.3576 * g + 0.1805 * b) / 0.95047
    y = 0.2126 * r + 0.7152 * g + 0.0722 * b
    z = (0.0193 * r + 0.1192 * g + 0.9505 * b) / 1.08883

    def f(t: float) -> float:
        return t ** (1 / 3) if t > 0.008856 else 7.787 * t + 16 / 116

    return 116 * f(y) - 16, 500 * (f(x) - f(y)), 200 * (f(y) - f(z))


def _delta_e(a: Color, b: Color) -> float:
    la, lb = _lab(a), _lab(b)
    return sum((p - q) ** 2 for p, q in zip(la, lb)) ** 0.5


def text_palette(elements: list[ElementList], c: dict) -> dict[str, Color]:
    """s5.color：量測產線的文字顏色歸併成調色盤。光照與壓縮會讓同一個顏色量出一片相近的值；
    ΔE 小於門檻的歸成一群，用字數最多的那個顏色代表；接近純黑或純白的再吸到純黑、純白。回傳（原色 → 定案色）。"""
    counts: Counter = Counter()
    for el in elements:
        if el.production_line.value != "image":
            continue
        for t in el.texts:
            for r in t.runs:
                counts[r.color.value.hex] += len(r.text.strip())
    tol = c.get("color_merge_delta_e", 12.0)
    centers: list[Color] = []
    out: dict[str, Color] = {}
    for hx, _ in counts.most_common():
        col = Color(r=int(hx[0:2], 16), g=int(hx[2:4], 16), b=int(hx[4:6], 16))
        near = min(centers, key=lambda z: _delta_e(z, col), default=None)
        if near is not None and _delta_e(near, col) <= tol:
            out[hx] = near
        else:
            centers.append(col)
            out[hx] = col
    black, white = Color(r=0, g=0, b=0), Color(r=255, g=255, b=255)
    snap = c.get("color_snap_black_white_delta_e", 10.0)
    for hx, col in list(out.items()):
        if _delta_e(col, black) <= snap:
            out[hx] = black
        elif _delta_e(col, white) <= snap:
            out[hx] = white
    return out


def bold_samples(elements: list[ElementList], w_of: dict[int, float]) -> list[tuple[float, float, int]]:
    """所有量測段的（字級 pt、筆畫粗細比、字數），給「同字級群組內」的相對粗體判斷用。
    模糊會讓筆畫一起變粗，而且字越小加粗得越多，所以只跟字級相近的文字比。"""
    out = []
    for el in elements:
        w = w_of.get(el.page_index, 1.0)
        for t in el.texts:
            for r in t.runs:
                if r.stroke_ratio:
                    out.append((r.font_size.value * w, r.stroke_ratio, len(r.text.strip())))
    return out


def _bold_group(pt: float, samples, c: dict) -> tuple[float | None, int]:
    """同字級群組（±25%）的（筆畫粗細比的加權中位數, 字數）。群組的字數不到 bold_group_min_chars 時中位數是 None。
    _relative_bold() 的規則與判斷點 s5.bold 的特徵（group_ratio、group_chars）共用這一份計算。"""
    group = sorted((r, n) for p_, r, n in samples if abs(p_ - pt) <= 0.25 * pt)
    total = sum(n for _, n in group)
    if total < c.get("bold_group_min_chars", 30):
        return None, total
    acc, median = 0.0, group[-1][0]
    for r, n in group:
        acc += n
        if acc >= total / 2:
            median = r
            break
    return median, total


def _relative_from_group(ratio: float, median: float | None, c: dict) -> bool | None:
    return None if median is None else ratio >= median * c.get("bold_relative_ratio", 1.3)


def _relative_bold(pt: float, ratio: float, samples, c: dict) -> bool | None:
    """同字級群組（±25%）中，筆畫粗細比的加權中位數當作「一般粗細」；明顯更粗才算粗體。群組裡的其他字太少時回傳 None（交給③的判斷）。"""
    median, _ = _bold_group(pt, samples, c)
    return _relative_from_group(ratio, median, c)


def _measured_run(r: TextRun) -> bool:
    """經過判斷點的字：量測來的（不是從檔案直接讀出來的）而且不是空白。"""
    return r.font_size.source != Provenance.EXACT and bool(r.text.strip())


def _unit(line: TextLine, j: int) -> str:
    """判斷點的單位 id：③那一行的 id ＋ 這段字在 TextLine.runs 裡的索引（規格 1「單位」）。"""
    return f"{line.id}#{j}"


def _page_median_rel(el: ElementList) -> float | None:
    """一頁所有量測字段的相對字級（③的字高 ÷ 頁寬）以字數加權的中位數；s5.bold 的 size_rel_page 用它當分母。
    用相對字級（不乘頁寬）：同一張圖改成 A4 或 A3，這個值不變。"""
    sizes = sorted((r.font_size.value, len(r.text.strip())) for t in el.texts for r in t.runs if _measured_run(r))
    if not sizes:
        return None
    total = sum(n for _, n in sizes)
    acc = 0.0
    for v, n in sizes:
        acc += n
        if acc >= total / 2:
            return v
    return sizes[-1][0]


def document_fonts(elements: list[ElementList]) -> dict[str, str]:
    """整份文件各書寫系統最可靠的字型（量測產線用）：信心值夠高的段落，依「字數 × 信心值 × 候選分數」投票。"""
    votes: dict[str, Counter] = {"cjk": Counter(), "latin": Counter()}
    for el in elements:
        for t in el.texts:
            for r in t.runs:
                cands = [fc for fc in r.font_candidates if not fc.name.startswith(_SKIP_FONTS)]
                if r.font_size.source == Provenance.EXACT or not cands:
                    continue
                top = cands[0]
                if r.font_size.confidence >= 0.5:
                    votes[_script(r.text)][top.name] += len(r.text.strip()) * r.font_size.confidence * max(top.score, 0.05)
    return {k: v.most_common(1)[0][0] for k, v in votes.items() if v}


def _settle(lines: list[TextLine], w: float, c: dict, doc_fonts: dict, decisions: dict | None = None) -> dict[int, tuple[float, float, str, float, bool, bool]]:
    """量測產線的段落內定案（s5.font、s5.font_size 的「同段投票」）：
    - 字級：段落內依「字數 × 信心值」取加權中位數；誤差範圍內（或差距小於 6%）的段一律用中位數，真的不同才保留。
    - 字型：同一書寫系統的段投票；某段自己的第一名信心低、或投票結果在它的前三名候選裡，就改用投票結果；
      整段都不可靠時用整份文件的字型。
    - 粗體與斜體：信心低的段跟隨段落多數。
    回傳（段的 id → 字級 pt、字級誤差 pt、字型、字型信心、粗體、斜體）。精確擷取的段不處理。

    字型與粗體是學習系統的判斷點（s5.font、s5.bold，見 mortise/decide）：上面的規則照舊先算好，再交給 choose()；
    這次執行有這個判斷點 × 這頁輸入分組的模型、而且模型有把握時才改用模型的答案，沒有模型時結果與規則完全相同。
    給了 decisions 就把每段字的判斷寫進 decisions[id(段)]（[s5.font, s5.bold]），由 _runs() 真的寫進成品時 commit()。
    特徵只用這裡本來就算好的量與規則的答案，不用其他段字的模型答案（規格 2.2 的框架規定）。"""
    picked = [(ln, j, r) for ln in lines for j, r in enumerate(ln.runs) if _measured_run(r)]
    runs = [r for _, _, r in picked]
    if not runs:
        return {}
    sizes = sorted((r.font_size.value * w, len(r.text.strip()) * max(r.font_size.confidence, 0.05)) for r in runs)
    total = sum(wt for _, wt in sizes)
    acc, median = 0.0, sizes[-1][0]
    for v, wt in sizes:
        acc += wt
        if acc >= total / 2:
            median = v
            break
    # 每段字的候選與書寫系統只算一次（下面逐段都要看整段的候選；以前每段重算一次，一段 n 段字要算 n² 次。結果完全相同）
    cands_of = {id(r): _candidates(r, c) for r in runs}
    script_of = {id(r): _script(r.text) for r in runs}
    votes: dict[str, Counter] = {"cjk": Counter(), "latin": Counter()}
    for r in runs:
        if cands_of[id(r)]:
            top = cands_of[id(r)][0]
            votes[script_of[id(r)]][top.name] += len(r.text.strip()) * max(r.font_size.confidence, 0.05) * max(top.score, 0.05)
    bold_votes = sum((1 if r.bold.value else -1) * r.bold.confidence * len(r.text.strip()) for r in runs)
    # 判斷點的頁面脈絡與特徵用的量（都是本來就有的量，不另做影像運算）
    group = doc_fonts.get("_page_group", UNKNOWN_GROUP)
    paper = bool(doc_fonts.get("_page_paper"))
    px_w = doc_fonts.get("_page_px_w") or None
    page_med = doc_fonts.get("_page_median_rel")
    page_med_pt = page_med * w if page_med else None
    bold_weight = sum(r.bold.confidence * len(r.text.strip()) for r in runs)
    para_vote = bold_votes / bold_weight if bold_weight > 0 else 0.0
    samples = doc_fonts.get("_bold_samples")
    out = {}
    for ln, j, r in picked:
        raw_pt = r.font_size.value * w
        pt = raw_pt
        err = (r.font_size.error or 0.0) * w
        n_chars = len(r.text.strip())
        few = n_chars <= 3 or r.font_size.confidence < 0.5  # 字太少或量不準：容許差距放寬
        rel = c.get("settle_size_rel", 0.06) * (2.5 if few else 1.0)
        if abs(pt - median) <= max(2 * err, rel * median):
            pt, err = median, min(err, 0.5 * median * c.get("settle_size_rel", 0.06))
        script = script_of[id(r)]
        cands = cands_of[id(r)]
        own = cands[0].name if cands else None
        own_conf = cands[0].score if cands else 0.0
        winner = votes[script].most_common(1)[0][0] if votes[script] else None
        backers = [x for x in runs if script_of[id(x)] == script and cands_of[id(x)] and cands_of[id(x)][0].name == winner]
        strength = max(cands_of[id(x)][0].score for x in backers) if backers else 0.0  # 支持贏家的段裡最高的分數
        weak_vote = not backers or strength < 0.3
        names = [fc.name for fc in cands[:3]]
        family, conf = own, own_conf
        if winner and not weak_vote and (winner in names or own_conf < c.get("settle_font_conf", 0.5) or r.font_size.confidence < 0.5):
            family, conf = winner, max(own_conf, 0.5)
        if (family is None or (weak_vote and conf < 0.3)) and doc_fonts.get(script):
            family, conf = doc_fonts[script], 0.4  # 整段都不可靠（例如單獨一個頁碼）：用整份文件的字型
        unit = _unit(ln, j)
        # ---------- 判斷點 s5.font：候選＝自己的前 5 名、段落投票的贏家、整份文件的字型（規則的答案一定在裡面）
        rule_family = family or "unknown"
        doc_font = doc_fonts.get(script)
        own_list = [(fc.name, fc.score) for fc in cands]
        f_cands = s5_font.candidates([nm for nm, _ in own_list], winner, doc_font, rule_family)
        f_rows = s5_font.rows(
            f_cands, own=own_list, votes=votes[script], winner=winner,
            winner_strength=strength, doc_font=doc_font,
            chars=n_chars, size_conf=r.font_size.confidence, cjk=script == "cjk", paper=paper, para_runs=len(runs), rule_family=rule_family,
        )
        d_font = decide.choose("s5.font", unit, group, f_rows, f_cands, f_cands.index(rule_family), float(conf))
        if d_font.by == "model":
            family, conf = f_cands[d_font.choice], float(d_font.model_conf or 0.0)
        # ---------- 判斷點 s5.bold：規則＝③有把握就用③、否則跟段落多數；量得到筆畫粗細時以同字級群組的相對粗細為準
        if r.bold.confidence >= 0.7:
            bold, source = r.bold.value, "s3"
        else:
            bold, source = bold_votes > 0, "para"
        grp, rel_b = None, None
        if r.stroke_ratio and samples:
            grp = _bold_group(pt, samples, c)  # 相對同字級文字的筆畫粗細
            rel_b = _relative_from_group(r.stroke_ratio, grp[0], c)
            if rel_b is not None:
                bold, source = rel_b, "relative"
        b_row = s5_bold.row(
            stroke_ratio=r.stroke_ratio, size_pt=raw_pt, page_median_pt=page_med_pt, para_median_pt=median, size_rel=r.font_size.value,
            page_px_w=px_w, s3_bold=r.bold.value, s3_bold_conf=r.bold.confidence, para_vote=para_vote, group=grp, rel_bold=rel_b,
            chars=n_chars, cjk=script == "cjk", paper=paper, size_conf=r.font_size.confidence,
            font_top_score=cands[0].score if cands else None,
        )
        b_conf = s5_bold.rule_conf(source=source, s3_conf=r.bold.confidence, para_vote=para_vote, group_ratio=b_row["group_ratio"],
                                   threshold=c.get("bold_relative_ratio", 1.3))
        d_bold = decide.choose("s5.bold", unit, group, [b_row], list(BINARY_LABELS), 1 if bold else 0, b_conf)
        if d_bold.by == "model":
            bold = bool(d_bold.choice)
        if decisions is not None:
            decisions[id(r)] = [d_font, d_bold]
        italic = r.italic.value
        out[id(r)] = (pt, err, family or "unknown", conf, bold, italic)
    # 定案成同一個字級的段，吸附時要用同一個容差，否則同一行的字可能一段吸到整數、一段保留原值（例如標題變成兩種字級、被當成兩層標題）
    widest: dict[float, float] = {}
    for v in out.values():
        widest[round(v[0], 6)] = max(widest.get(round(v[0], 6), 0.0), v[1])
    return {k: (v[0], widest[round(v[0], 6)], *v[2:]) for k, v in out.items()}


def _runs(lines: list[TextLine], joiners: list[str], w: float, c: dict, subs: dict[str, str], doc_fonts: dict[str, str] | None = None, settled: dict | None = None, snap: bool = True, decisions: dict | None = None) -> list[StyledRun]:
    """把一段的各行接起來，樣式相同的相鄰文字併成一段。量測產線的值先做段落內定案（_settle）；
    呼叫端已經在更大的範圍定案過（例如整張表格，見 _table）就傳 settled 進來，同時傳那次定案的 decisions。
    snap=False 時字級不吸附格點（給 _keep_breaks 比較斷行用）。
    判斷點：snap=True 而且真的取用 settled 的那段字，才 commit() 它的判斷（試算的那次不算，見規格 2.3）。"""
    step = f"{NAME}.font_size@{VERSION}"
    snap_scale = float((doc_fonts or {}).get("_snap_scale", 1.0))
    if settled is None:
        decisions = {}
        settled = _settle(lines, w, c, doc_fonts or {}, decisions)
    elif decisions is None:
        decisions = {}  # 呼叫端只給了定案、沒給判斷：沒有東西可以 commit
    out: list[StyledRun] = []
    for i, line in enumerate(lines):
        for j, r in enumerate(line.runs):
            text = r.text
            if j == 0 and i > 0 and joiners[i - 1]:
                text = joiners[i - 1] + text
            if id(r) in settled:
                pt, err, family, fconf, bold, italic = settled[id(r)]
                if snap:
                    for d in decisions.get(id(r), ()):
                        decide.commit(d)
                size = _snap_size(pt, c, r.font_size, step, err, snap_scale) if snap else measured(round(pt, 3), r.font_size.confidence, r.font_size.source, step, error=err or None)
                font = _font(r, subs, family, fconf)
            elif not snap:
                size = measured(round(r.font_size.value * w, 3), r.font_size.confidence, r.font_size.source, step)  # 同 _snap_size 不吸附的結果
                font = _font(r, subs)
                bold, italic = r.bold.value, r.italic.value
            else:
                size = _snap_size(r.font_size.value * w, c, r.font_size, step, scale=snap_scale)
                font = _font(r, subs)
                bold, italic = r.bold.value, r.italic.value
            color = r.color.value
            if r.color.source != Provenance.EXACT:
                color = (doc_fonts or {}).get("_palette", {}).get(color.hex, color)
                lab = _lab(color)
                chroma = (lab[1] ** 2 + lab[2] ** 2) ** 0.5
                stroke_px = (r.stroke_ratio or 0.0) * r.font_size.value * (doc_fonts or {}).get("_page_px_w", 0)
                thin = 0 < stroke_px < c.get("thin_stroke_px", 2.5)  # 筆畫太細：核心顏色會被模糊與反鋸齒沖淡，量到的灰不可信
                # 「小字」看的是工作影像上的字高（像素），不是 pt：同一張照片換個頁面大小，筆畫的像素數不變
                small_on_paper = (doc_fonts or {}).get("_page_paper") and r.font_size.value * (doc_fonts or {}).get("_page_px_w", 0) < c.get("paper_small_text_px", 23.0)
                thin = thin or bool(small_on_paper)  # 白紙上的小字：照片解析度下筆畫只有一兩個像素，量到的灰多半是黑字被沖淡
                if (thin or r.color.confidence < c.get("dark_text_conf", 0.6)) and chroma < 12 and lab[0] < c.get("dark_text_max_l", 60):
                    color = Color(r=0, g=0, b=0)  # 細筆畫被模糊沖淡的深灰：當成黑字
            sr = StyledRun(text=text, font=font, size_pt=size, bold=bold, italic=italic, color=color)
            if out and (out[-1].font.family.value, out[-1].size_pt.value, out[-1].bold, out[-1].italic) == (sr.font.family.value, sr.size_pt.value, sr.bold, sr.italic) and _same_color(out[-1].color, sr.color, r.color.source):
                out[-1] = out[-1].model_copy(update={"text": out[-1].text + text})
            else:
                out.append(sr)
    if out:  # 段尾的空白沒有意義
        out[-1] = out[-1].model_copy(update={"text": out[-1].text.rstrip()})
    return [r for r in out if r.text]


def _slack_pt(c: dict, page_w: float) -> float:
    """會換行的文字框多留的寬度（pt），見 settings.box_width_slack_pt。"""
    return float(c["box_width_slack_pt"])


_WRAP_EPS_PT = 0.05  # 與 ai_pdf 的 wrap_epsilon_pt 相同：斷行寬度的浮點容許誤差
_BREAK_MARGIN = 0.0025  # 比較吸附前後的斷行時，框寬前後各放寬這個比例（400 pt 寬的框約 1 pt）


def _wrap_starts(runs: list[StyledRun], width: float, indent: float) -> list[int] | None:
    """用成品的字型（找不到就用驗證字型）把一段在 width（pt）裡貪婪斷行，回傳每行第一個字的序號（exporters/wrap_window.py）。
    斷行規則與各輸出器共用的 ai_pdf._break_lines 相同。量不到字型回傳 None。"""
    from ..exporters.wrap_window import wrap_starts

    return wrap_starts(runs, width, indent)


def _source_starts(lines: list[TextLine], joiners: list[str]) -> list[int]:
    """原圖每一行在這一段文字（_runs 把各行接起來的字串）裡從第幾個字開始。
    _runs 把接合字元（空白）放在下一行的開頭；貪婪斷行在空白後斷開，所以下一行從接合字元之後算起。"""
    starts, pos = [], 0
    for i, line in enumerate(lines):
        if i > 0 and line.runs and i - 1 < len(joiners):
            pos += len(joiners[i - 1])
        starts.append(pos)
        pos += sum(len(r.text) for r in line.runs)
    return starts


_SOURCE_BREAK_MAX_EM = 0.25  # 照原圖斷行加寬文字框時，最長一行最多比原框寬這麼多個字高（墨跡與前進寬度的差，行首行尾合計約 0.1 個字高）
# 加寬時框寬放在 lo（最長一行）之後多少：範圍的一半，但最多這麼多個字高。範圍全開（下一個字差很多才會被拉上來，
# 例如段落最後一行、或下一個字很長）時不必放到正中間，多留 0.1 個字高給目標軟體略寬的字就夠了
_SOURCE_BREAK_PAD_EM = 0.1


def _default_border_pt(w: float, ref_w: float, c: dict) -> float:
    """量不到框線粗細時的預設粗細（pt）：基準頁寬（ref_w）下 0.5 pt，頁面是基準的幾倍就乘幾倍，最細 table_border_min_pt（見 _table）。"""
    return max(float(c.get("table_border_min_pt", 0.25)), 0.5 * w / ref_w if ref_w > 0 else 0.5)


def _fit_source_breaks(paras: list[tuple[list[StyledRun], float, list[int]]], width: float) -> float | None:
    """會換行的框：原圖的斷行用成品字型在原框寬（width，pt）裡排不下時，回傳剛好排得下的框寬；不必改或改不了回傳 None。

    為什麼：框寬來自原圖這段字的墨跡外框，墨跡比字的前進寬度略窄（行首、行尾的字各有一點左右留白）；
    最長的一行可能差不到 1 pt 就排不下，最後一個字被擠到下一行。以前只靠固定 1.5 pt 的餘裕（box_width_slack_pt）
    碰巧蓋過去，但 1.5 pt 是絕對值，同一張圖頁面設大時餘裕相對變小就蓋不過（合成資料實測：截圖的「排版一」在 1 倍頁寬時
    PowerPoint 排得下，0.71 與 1.41 倍時「一」被擠到下一行，PowerPoint 的分數 0.995 → 0.80；可編輯 PDF 不加餘裕，三種頁寬都擠下去）。
    做法：各段原圖每行從第幾個字開始是已知的；用成品字型算出照原圖斷行的框寬範圍 [lo, hi)（exporters/wrap_window.window：
    lo＝最長一行，hi＝下一個字被拉上來的寬度），框寬改成 lo ＋ min(範圍的一半, _SOURCE_BREAK_PAD_EM 個字高)。
    只在下列條件都成立時才改：
      (a) 原框寬排出來至少有一段和原圖斷行不同，而且原框寬比 lo 窄（只加寬、不縮窄：左右對齊的段縮窄會改變每行的寬）；
      (b) 範圍至少有 lo 的 _BREAK_MARGIN 那麼寬（太窄的話輸出器的字寬差一點就會換行，加寬也沒有用）；
      (c) 最長一行比原框寬多不到最大字級的 _SOURCE_BREAK_MAX_EM 倍（差更多表示字級量錯，不靠加寬遮掩）。
    (c) 以前看的是「加寬後的框寬 − 原框寬」，框寬又放在範圍正中間：範圍全開（hi＝lo＋0.5 個字高）時中間點一定比原框寬多
    0.25 個字高以上，所以「只差 0.07～0.23 pt」的框永遠不加寬，原生 PDF 的斷行反而錯了（合成資料：two_column_notes.pdf
    原尺寸 Word 可重排 0.925 → 0.486）。現在 (c) 看 lo，加寬後的位置另用 _SOURCE_BREAK_PAD_EM 限制。
    用的都是比例，與頁面大小無關。"""
    from ..exporters.wrap_window import window

    if not paras:
        return None
    current = [_wrap_starts(runs, width + _WRAP_EPS_PT, indent) for runs, indent, _ in paras]
    if any(cur is None for cur in current) or all(cur == starts for cur, (_, _, starts) in zip(current, paras)):
        return None  # 量不到字型，或原框寬已經照原圖斷行
    size = max(float(r.size_pt.value) for runs, _, _ in paras for r in runs) if any(runs for runs, _, _ in paras) else 0.0
    got = window(paras, 2 * _SOURCE_BREAK_MAX_EM * size)
    if got is None:
        return None
    lo, hi = got
    if lo <= width or hi - lo < _BREAK_MARGIN * lo or lo - width > _SOURCE_BREAK_MAX_EM * size:
        return None
    return lo + min((hi - lo) / 2, _SOURCE_BREAK_PAD_EM * size)


def _keep_breaks(runs: list[StyledRun], unsnapped, width: float, indent: float, slack: float) -> list[StyledRun]:
    """字級吸附不可以改變斷行。

    為什麼：吸附到整數或半點是為了讓使用者看到整齊的字級，本身不帶任何版面資訊；
    但吸附的方向取決於量到的值落在格點的哪一邊，同一張照片只要頁面大小差一點（字級的 pt 數跟著等比例變），
    就會一下吸大、一下吸小。吸小時每行變窄，下一行的第一個字可能被拉上來（實測：同一張投影片照片，
    同一段在不同頁面大小吸到 18.33／19.0／19.72 pt（換回原尺寸），19.0 時「inside」擠進上一行，逐行分數 0.89 → 0.74）；
    吸大時可能放不下，多折一行。往下吸附一樣會把字拉上來，所以唯一一定安全的做法是「不吸附」。

    做法：用成品字型在兩個寬度（PDF／SVG 的斷行寬度＝原框寬，以及 Word／PowerPoint 的框寬＝原框寬＋餘裕）各排一次，
    吸附後的斷行與不吸附的不同，就整段改回不吸附的字級。量不到字型時照舊吸附。
    吸附後「碰巧」比較接近原圖斷行的情況也不採用：那只在某些頁面大小成立，會讓同一張照片的結果隨頁面大小跳動。
    unsnapped 是產生不吸附版本的函式（大多數段落用不到，省得每段都算兩次）。"""
    if not any(r.size_pt.source == Provenance.SNAPPED for r in runs):
        return runs
    raw = unsnapped()
    for bw in (width + _WRAP_EPS_PT, width + slack):
        b = _wrap_starts(raw, bw, indent)
        if b is None:
            return runs
        # 寬度前後各差 _BREAK_MARGIN 也要一樣：輸出器的字寬和這裡量的不一定分毫不差，只差 0.05 pt 就換行的情況不算「斷行相同」
        for f in (1.0 - _BREAK_MARGIN, 1.0, 1.0 + _BREAK_MARGIN):
            a = _wrap_starts(runs, bw * f, indent)
            if a is None:
                return runs
            if a != b:
                return raw
    return runs


def _same_color(a: Color, b: Color, source: Provenance) -> bool:
    """精確擷取要完全相同；量測值差距在 ΔRGB 12 以內視為同色（反鋸齒與壓縮的雜訊）。"""
    if source == Provenance.EXACT:
        return a == b
    return max(abs(a.r - b.r), abs(a.g - b.g), abs(a.b - b.b)) <= 12


# ---------- s5.paragraph ----------


def _line_spacing(lines: list[TextLine], pitch: float | None, runs: list[StyledRun], w: float, c: dict, same_source: bool, px_w: float = 0.0):
    """行距：量得到基線間距才有意義。能整齊對上倍數就用倍數，否則用固定值（pt）。
    「行距一致」看的是工作影像上的像素（px_w 是工作影像寬度）：基線位置的量測誤差以像素計，與頁面大小無關；
    沒有工作影像寬度時退回舊的 0.15 pt。"""
    step = f"{NAME}.paragraph@{VERSION}"
    if pitch is None or not runs:
        return None
    pitch_pt = pitch * w
    inner = [b.baseline[0].y - a.baseline[0].y for a, b in zip(lines, lines[1:])]
    spread = (max(inner) - min(inner)) if inner else 0.0
    consistent = bool(inner) and (spread * px_w <= c.get("line_spacing_consistent_px", 0.3125) if px_w > 0 else spread * w <= 0.15)
    size = max(r.size_pt.value for r in runs)
    multiple = pitch_pt / (size * c["font_line_height"])
    if same_source and consistent:
        for cand in c["line_spacing_candidates"]:
            if abs(multiple - cand) <= c["line_spacing_tolerance"]:
                return measured(LineSpacing(mode=LineSpacingMode.MULTIPLE, value=cand), 0.7, Provenance.SNAPPED, step, error=abs(multiple - cand))
    return measured(LineSpacing(mode=LineSpacingMode.EXACT, value=round(pitch_pt, 1)), 0.8 if consistent else 0.6, Provenance.MEASURED, step)


def _tag_styles(page: StyledPage, sig_to_id: dict[tuple, str]) -> StyledPage:
    boxes = []
    for tb in page.text_boxes:
        ps = []
        for p in tb.paragraphs:
            r = max(p.runs, key=lambda x: len(x.text)) if p.runs else None
            sid = sig_to_id.get((r.font.family.value, r.size_pt.value, r.bold, r.italic, r.color.hex)) if r else None
            ps.append(p.model_copy(update={"style_id": sid}))
        boxes.append(tb.model_copy(update={"paragraphs": ps}))
    return page.model_copy(update={"text_boxes": boxes})


# ---------- 修正單 ----------


_STYLE_FIELDS = ("bold", "italic", "font_family")  # 第一期指向表格儲存格時一律略過的修正（規格 2.3）


def _as_bool(v) -> bool | None:
    """粗體、斜體修正的值：JSON 布林（API 已經檢查過）；為了舊資料也認 "true"／"false"、1／0。認不得 → None（略過這張修正）。"""
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)) and v in (0, 1):
        return bool(v)
    if isinstance(v, str) and v.strip().lower() in ("true", "false", "1", "0"):
        return v.strip().lower() in ("true", "1")
    return None


def _apply_corrections(doc: StyledDoc, corrections: list[Correction], subs: dict[str, str], units_of: dict[str, list[str]] | None = None) -> StyledDoc:
    """⑤接受的修正（指定文字框或段落的編號）：
    font_family、font_size_pt、color（十六進位）、align、text（改一段的文字，指名段落編號）、
    bold、italic（值是 true／false：把目標文字框或段落的每一段字都設成這個值）；
    （⑦驗證為某個格式的渲染差異開的修正單，例如 PowerPoint 的框寬與位移，送給⑥該格式的輸出器，不改成品文件。）
    表格儲存格（編號為「表格編號#列,欄」）的 formula：值為 accept 表示採用推論的公式，或直接給公式，空值表示不用公式。
    第一期表格儲存格不接受 bold、italic、font_family 修正：指向儲存格的這三種修正一律略過。
    units_of（段落 id → 這段裡的判斷點單位）：套用 bold、font_family 時，對每個受影響的單位呼叫 override()，
    追蹤裡記成使用者的答案（italic 沒有判斷點，不呼叫）。
    """
    if not corrections:
        return doc
    units_of = units_of or {}
    corrections = [c for c in corrections if not (c.field in _STYLE_FIELDS and "#" in (c.element_id or ""))]
    pages = []
    for page in doc.pages:
        tables = []
        for t in page.tables:
            cells = list(t.cells)
            for c in corrections:
                if c.field != "formula" or not c.element_id or "#" not in c.element_id:
                    continue
                tid, pos = c.element_id.split("#", 1)
                if tid != t.id:
                    continue
                r, k = (int(v) for v in pos.split(","))
                for i, cell in enumerate(cells):
                    if (cell.row, cell.col) == (r, k):
                        value = cell.formula_candidate if c.new_value in (True, "accept") else (str(c.new_value) if c.new_value else None)
                        cells[i] = cell.model_copy(update={"formula": value})
            tables.append(t.model_copy(update={"cells": cells}))
        page = page.model_copy(update={"tables": tables})
        boxes = []
        for tb in page.text_boxes:
            box = tb.box
            paragraphs = list(tb.paragraphs)
            for c in corrections:
                hits_box = c.element_id == tb.id
                for i, p in enumerate(paragraphs):
                    if not (hits_box or c.element_id == p.id):
                        continue
                    if c.field == "align":
                        paragraphs[i] = p.model_copy(update={"align": Align(c.new_value)})
                        continue
                    if c.field == "text":
                        if hits_box and len(paragraphs) > 1:
                            continue  # 指名文字框但框裡有多段：不知道要改哪一段
                        head = p.runs[0] if p.runs else None
                        if head is not None:
                            paragraphs[i] = p.model_copy(update={"runs": [head.model_copy(update={"text": str(c.new_value)})], "text_locked": True})
                            # 整段只剩第一段字的樣式：其他段字的判斷結果不在產物裡了，追蹤不可以再把它們當成寫進去的值
                            for u in units_of.get(p.id, ()):
                                decide.supersede("s5.bold", u, BINARY_LABELS[1] if head.bold else BINARY_LABELS[0])
                                decide.supersede("s5.font", u, head.font.family.value)
                        continue
                    flag = _as_bool(c.new_value) if c.field in ("bold", "italic") else None
                    if c.field in ("bold", "italic") and flag is None:
                        continue  # 值認不得：不動這一段
                    if c.field == "bold":
                        for u in units_of.get(p.id, ()):
                            decide.override("s5.bold", u, BINARY_LABELS[1] if flag else BINARY_LABELS[0])
                    elif c.field == "font_family":
                        for u in units_of.get(p.id, ()):
                            decide.override("s5.font", u, str(c.new_value))
                    runs = []
                    for r in p.runs:
                        if c.field == "bold":
                            r = r.model_copy(update={"bold": flag})
                        elif c.field == "italic":
                            r = r.model_copy(update={"italic": flag})
                        elif c.field == "font_family":
                            vf, sub = verification_font(str(c.new_value), subs, r.font.east_asian)
                            fam = measured(str(c.new_value), 1.0, Provenance.USER, "user").model_copy(update={"locked": True})
                            r = r.model_copy(update={"font": r.font.model_copy(update={"family": fam, "verification_family": vf, "is_substituted": sub})})
                        elif c.field == "font_size_pt":
                            r = r.model_copy(update={"size_pt": measured(float(c.new_value), 1.0, Provenance.USER, "user").model_copy(update={"locked": True})})
                        elif c.field == "color":
                            hx = str(c.new_value).lstrip("#")
                            r = r.model_copy(update={"color": Color(r=int(hx[0:2], 16), g=int(hx[2:4], 16), b=int(hx[4:6], 16))})
                        runs.append(r)
                    paragraphs[i] = paragraphs[i].model_copy(update={"runs": runs})
            boxes.append(tb.model_copy(update={"box": box, "paragraphs": paragraphs}))
        pages.append(page.model_copy(update={"text_boxes": boxes}))
    return doc.model_copy(update={"pages": pages})
