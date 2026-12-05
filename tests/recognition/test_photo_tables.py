"""照片裡的格線表格：儲存格不可疊字、不可重複、不可有游離文字框蓋在表格上。

全部用合成資料：mortise.eval.synth.table_page_pdf 畫的虛構課表（原生 PDF），畫成影像後加上翻拍干擾，
答案（每一格的字）直接從原生 PDF 的文字層取。

端到端測試量的是「可編輯 PDF 裡每一格畫出來的字」和答案的字元錯誤率（CER，不計空白）。門檻的依據（同一張合成照片實測）：
- 修好之後：47 個有字的格子（14 列 × 4 欄，其餘是空白格）合計 CER 0.1%，最差的一格 2.1%（OCR 偶爾認錯一兩個小字）。
- 修之前（疊字）：格子裡的字被折成比原圖多的行、畫進下一列，合計 CER 17.6%，最差的一格 153%（多出別格的一整段），
  7 格超過 25%，另有一格原本空白的格子被畫進字。
門檻放在兩者之間、靠近修好的一側：合計 ≤ 6%、每一格 ≤ 25%。一格有 4 到 84 個字（中位數 33），認錯幾個字就到 5%～25%，
門檻留空間給 OCR 與字型環境的差異；疊字一定會讓某一格多出或少掉一整行（一行中位數 19 個字、最多 29 個字，
對中位數的格子是 58%，遠超過 25%）。
"""

from __future__ import annotations

import math
from pathlib import Path
from types import SimpleNamespace as NS

import cv2
import numpy as np
import pypdfium2 as pdfium
import pytest
from PIL import Image

from mortise.artifacts import Intent, Layout, OutputFormat, StyledDoc
from mortise.eval import synth as S

_ROWS = 13  # 課表的內文列數（另有一列表頭）
_TABLE_SEED = 0
_PHOTO_SEED = 703
_CELL_CER_MAX = 0.25
_TOTAL_CER_MAX = 0.06


# ---------------------------------------------------------------- 共用


def _norm(s: str) -> str:
    return "".join(ch for ch in s if not ch.isspace())


def _cer(hyp: str, ref: str) -> float:
    a, b = _norm(hyp), _norm(ref)
    if not b:
        return 0.0 if not a else 1.0
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1] / len(b)


def _chars(pdf: Path | bytes) -> tuple[list[tuple[str, float, float, float]], float]:
    """PDF 第一頁的每個字（字、中心 x、中心 y、字身高），座標是 pt、原點左上；用字型的字身框（loose），同一行的字中心一樣高。回傳（字、頁寬）。"""
    doc = pdfium.PdfDocument(pdf if isinstance(pdf, bytes) else str(pdf))
    try:
        pg = doc[0]
        w, h = pg.get_size()
        tp = pg.get_textpage()
        out = []
        for i in range(tp.count_chars()):
            ch = tp.get_text_range(i, 1)
            if not ch.strip():
                continue
            l, b, r, t = tp.get_charbox(i, loose=True)
            out.append((ch, (l + r) / 2, h - (b + t) / 2, t - b))
        return out, w
    finally:
        doc.close()


def _grid_text(chars, xs: list[float], ys: list[float]) -> dict[tuple[int, int], str]:
    """依格線把字分到各格（一行一行由上而下、行內由左而右排好）。格線外的字不算。"""
    out: dict[tuple[int, int], list] = {}
    for ch, x, y, hh in chars:
        if not (xs[0] <= x <= xs[-1] and ys[0] <= y <= ys[-1]):
            continue
        c = max(k for k in range(len(xs) - 1) if xs[k] <= x)
        r = max(k for k in range(len(ys) - 1) if ys[k] <= y)
        out.setdefault((r, c), []).append((y, x, ch, hh))
    text = {}
    for key, items in out.items():
        lines: list[list] = []
        for it in sorted(items):
            if lines and it[0] - lines[-1][0][0] <= 0.5 * max(it[3], 1.0):
                lines[-1].append(it)
            else:
                lines.append([it])
        text[key] = "\n".join("".join(ch for _, _, ch, _ in sorted(ln, key=lambda t: t[1])) for ln in lines)
    return text


def _truth_grid() -> tuple[list[float], list[float]]:
    """synth.table_page_pdf 的格線（pt、原點左上）：表格上緣在頁頂往下 124 pt，表頭列高 24 pt、其餘 40 pt；欄界見該函式。"""
    from reportlab.lib.pagesizes import A4

    W, _ = A4
    xs = [56.0, 104.0, 252.0, 400.0, W - 56.0]
    ys = [124.0, 148.0] + [148.0 + 40.0 * k for k in range(1, _ROWS + 1)]
    return xs, ys


# ---------------------------------------------------------------- 端到端：翻拍的課表


@pytest.fixture(scope="module")
def photo_table(tmp_path_factory):
    from mortise.pipeline import Pipeline

    tmp = tmp_path_factory.mktemp("photo_table")
    pdf = S.table_page_pdf(seed=_TABLE_SEED, rows=_ROWS)
    img, _ = S.render_pdf_page(pdf, 0, 150.0)
    out, _, _ = S.degrade(img, "photo", _PHOTO_SEED, 1.0)
    png = tmp / "table_photo.png"
    Image.fromarray(out).save(png)
    pipe = Pipeline(tmp / "job")
    pipe.start(png, png.name, Intent(outputs=[OutputFormat.PDF]))
    report = pipe.run()
    truth_chars, _ = _chars(pdf)
    xs, ys = _truth_grid()
    return NS(pipe=pipe, report=report, truth=_grid_text(truth_chars, xs, ys))


def test_photo_table_grid_found(photo_table):
    """③ 找到整張格線表格（列數、欄數與原圖相同）。"""
    lay = photo_table.pipe.store.load("s4/layout", Layout)
    tables = lay.pages[0].tables
    assert len(tables) == 1
    t = tables[0]
    assert t.ruled and (len(t.row_lines) - 1, len(t.col_lines) - 1) == (_ROWS + 1, 4)


def test_photo_table_each_cell_text_once_and_no_free_text_over_table(photo_table):
    """④ 每一格的字都分進對的格子、只出現一次；沒有任何文字框（不在格子裡的字）蓋在表格上。"""
    lay = photo_table.pipe.store.load("s4/layout", Layout)
    from mortise.artifacts import ElementList

    el = photo_table.pipe.store.load("s3/page-001", ElementList)
    pl = lay.pages[0]
    t = pl.tables[0]
    pars = {p.id: p for p in pl.paragraphs}
    lines = {ln.id: ln for ln in el.texts}
    seen: dict[str, int] = {}
    for cl in t.cells:
        for pid in cl.paragraph_ids:
            for lid in pars[pid].line_ids:
                seen[lid] = seen.get(lid, 0) + 1
    assert all(v == 1 for v in seen.values())
    l, top, r, b = t.quad.bbox
    for tb in pl.text_boxes:
        x0, y0, x1, y1 = tb.quad.bbox
        ov = max(0.0, min(x1, r) - max(x0, l)) * max(0.0, min(y1, b) - max(y0, top))
        assert ov <= 0.1 * max((x1 - x0) * (y1 - y0), 1e-12), [lines[i].text for pid in tb.paragraph_ids for i in pars[pid].line_ids]
    # 每一格的字（④ 分到的行）和答案對得上
    xs, ys = t.col_lines, t.row_lines
    for cl in t.cells:
        text = " ".join(lines[i].text for pid in cl.paragraph_ids for i in pars[pid].line_ids)
        ref = photo_table.truth.get((cl.row, cl.col), "")
        assert _cer(text, ref) <= _CELL_CER_MAX, (cl.row, cl.col, text, ref)


def test_photo_table_pdf_cells_match_without_overflow(photo_table):
    """⑥ 可編輯 PDF：每一格裡畫出來的字和答案相同（CER 門檻見檔頭），字不可畫到別的格子或表格外，也不可重複。"""
    styled = photo_table.pipe.store.load("s5/styled_doc", StyledDoc)
    tb = styled.pages[0].tables[0]
    xs = [tb.box.x]
    for w in tb.col_widths_pt:
        xs.append(xs[-1] + w)
    ys = [tb.box.y]
    for h in tb.row_heights_pt:
        ys.append(ys[-1] + h)
    chars, _ = _chars(photo_table.pipe.output_path("pdf"))
    got = _grid_text(chars, xs, ys)
    errs, total = 0.0, 0
    for key, ref in photo_table.truth.items():
        cer = _cer(got.get(key, ""), ref)
        assert cer <= _CELL_CER_MAX, (key, got.get(key, ""), ref)
        errs += cer * len(_norm(ref))
        total += len(_norm(ref))
    assert errs / total <= _TOTAL_CER_MAX
    assert set(got) <= set(photo_table.truth)  # 沒有字畫進原本空白的格子（疊字最常見的樣子）
    n_out = sum(len(_norm(v)) for v in got.values())
    assert abs(n_out - total) <= 0.03 * total  # 沒有重複畫的字
    # 表格範圍外、但緊貼表格下緣的字（溢出最後一列）也不可以有
    below = [ch for ch, x, y, _ in chars if xs[0] <= x <= xs[-1] and ys[-1] < y <= ys[-1] + 20]
    assert not below


# ---------------------------------------------------------------- ③ 格線：陰影、文字框蓋到格線


def _ruled_scene(shadow: bool, quads_over_rule: bool, quads_over_row: bool = False):
    """白紙上 5 列 × 3 欄的格線表格（線粗 2 px），每格一個字串；可選加上左半邊的濃陰影、第一欄的文字框往左蓋過外框直線、
    第三列的文字框往下蓋過整條列線。回傳（影像、文字遮罩、文字框、應有的橫線數、應有的直線數）。"""
    H, W = 600, 980
    img = np.full((H, W, 3), 246, np.uint8)
    xs = [120, 380, 640, 860]
    ys = [150, 194, 238, 282, 326, 370]  # 列高 44 px：和翻拍文件裡的小表格差不多，文字框幾乎和列一樣高
    for x in xs:
        cv2.line(img, (x, ys[0]), (x, ys[-1]), (40, 40, 40), 2)
    for y in ys:
        cv2.line(img, (xs[0], y), (xs[-1], y), (40, 40, 40), 2)
    quads = []
    mask = np.zeros((H, W), bool)
    words = ["Alpha 12", "Bravo 340", "Charlie 7", "Delta 55", "Echo 901"]
    for r in range(len(ys) - 1):
        for k in range(len(xs) - 1):
            txt = words[(r + k) % len(words)]
            org = (xs[k] + 14, ys[r] + 30)
            cv2.putText(img, txt, org, cv2.FONT_HERSHEY_SIMPLEX, 0.7, (30, 30, 30), 2, cv2.LINE_AA)
            (tw, th), base = cv2.getTextSize(txt, cv2.FONT_HERSHEY_SIMPLEX, 0.7, 2)
            x0, y0, x1, y1 = org[0] - 3, org[1] - th - 4, org[0] + tw + 3, org[1] + base + 2
            if quads_over_rule and k == 0:
                # OCR 的文字框把外框直線也框進去、上下幾乎碰到格線（實際發生過：文字框 33 px 高、列高約 33 px，
                # 左邊直線被文字遮罩切成一小段一小段，整欄不見）
                x0, y0, y1 = xs[0] - 6, ys[r] + 4, ys[r + 1] - 4
            if quads_over_row and r == 2:
                # OCR 的文字框把下面的列線也框進去、左右幾乎碰到直線：整條列線都在文字框裡，露在框外的只有交叉處幾個像素
                x0, x1, y1 = xs[k] + 2, xs[k + 1] - 2, ys[r + 1] + 8
            quads.append([[x0, y0], [x1, y0], [x1, y1], [x0, y1]])
            mask[y0:y1, x0:x1] = True
    if shadow:
        g = np.ones((H, W), np.float32)
        g[:, : int(W * 0.45)] = 0.42
        g = cv2.GaussianBlur(g, (0, 0), 25)
        img = (img.astype(np.float32) * g[..., None]).clip(0, 255).astype(np.uint8)
    rng = np.random.default_rng(5)
    img = (img.astype(np.float32) + rng.normal(0, 3.0, img.shape)).clip(0, 255).astype(np.uint8)
    return img, mask, quads, len(ys), len(xs)


@pytest.mark.parametrize("shadow,quads_over_rule", [(True, False), (False, True), (True, True)])
def test_ruled_table_under_shadow_and_text_boxes(shadow, quads_over_rule):
    """陰影裡的格線、被文字框蓋到的外框直線都要找得到（不能只剩亮處的幾列、也不能少一欄）。"""
    from mortise.recognition.regions import find_regions

    img, mask, quads, nh, nv = _ruled_scene(shadow, quads_over_rule)
    regs = find_regions(img, mask, text_quads=quads)
    tables = [r for r in regs if r.kind == "table"]
    assert len(tables) == 1, [(r.kind, r.bbox) for r in regs]
    g = tables[0].table
    assert g.has_ruling and (len(g.h_lines), len(g.v_lines)) == (nh, nv)


def test_row_rule_under_text_boxes_is_kept():
    """整條列線都被文字框蓋住（露在框外的只有交叉處幾個像素）：單看「露在文字框外多長」會被當成字的筆畫丟掉、少一列。
    這條線穿過每一條直線、兩頭剛好停在外框上，是格線不是字（實測：一張翻拍文件的小表格少了中間一條列線）。"""
    from mortise.recognition.regions import find_regions

    img, mask, quads, nh, nv = _ruled_scene(False, False, quads_over_row=True)
    regs = find_regions(img, mask, text_quads=quads)
    tables = [r for r in regs if r.kind == "table"]
    assert len(tables) == 1, [(r.kind, r.bbox) for r in regs]
    g = tables[0].table
    assert g.has_ruling and (len(g.h_lines), len(g.v_lines)) == (nh, nv), (g.h_lines, g.v_lines)


def test_text_strokes_are_not_table_rules():
    """字的長直筆畫（例如大字的 I、l）只比文字框長出一兩個像素，不能被當成格線多切出一欄。"""
    from mortise.recognition.regions import find_regions

    H, W = 500, 900
    img = np.full((H, W, 3), 246, np.uint8)
    quads = []
    mask = np.zeros((H, W), bool)
    for i, txt in enumerate(["Illinois Hill", "Lilli III"]):
        org = (120, 160 + 160 * i)
        cv2.putText(img, txt, org, cv2.FONT_HERSHEY_SIMPLEX, 3.0, (30, 30, 30), 6, cv2.LINE_AA)
        (tw, th), base = cv2.getTextSize(txt, cv2.FONT_HERSHEY_SIMPLEX, 3.0, 6)
        x0, y0, x1, y1 = org[0] - 2, org[1] - th - 2, org[0] + tw + 2, org[1] + base + 2
        quads.append([[x0, y0], [x1, y0], [x1, y1], [x0, y1]])
        mask[y0:y1, x0:x1] = True
    regs = find_regions(img, mask, text_quads=quads)
    assert not [r for r in regs if r.kind == "table"]


# ---------------------------------------------------------------- ④ 格內的硬換行


def _line(text: str, x0: float, x1: float, base_y: float, size: float):
    xs = list(np.linspace(x0, x1, sum(1 for ch in text if ch.strip())))
    return NS(text=text, font_size=size, baseline=[NS(x=x0, y=base_y)], quad=NS(bbox=(x0, base_y - size, x1, base_y + 0.2 * size), width=x1 - x0),
              runs=[NS(char_x=xs)], id=text)


def test_cell_groups_keep_independent_lines_apart():
    """一格裡各自獨立的幾行（右邊還有很多空間卻換行）分成不同段落；被格寬逼著折的行留在同一段。"""
    from mortise.stages.s4_structure import _cell_groups

    size = 0.012
    a = _line("shed seed pruning", 0.10, 0.21, 0.30, size)  # 右邊離格子右緣還很遠
    b = _line("harvest orchard pruning tools and more", 0.10, 0.345, 0.30 + 1.25 * size, size)  # 排到格子右緣附近
    c = _line("volunteer", 0.10, 0.16, 0.30 + 2.5 * size, size)
    groups = _cell_groups([a, b, c], right_limit=0.35)
    assert [[ln.text for ln in g] for g, _ in groups] == [["shed seed pruning"], ["harvest orchard pruning tools and more", "volunteer"]]
    assert groups[0][1] == pytest.approx(1.25 * size)  # 分出來的單行段落帶著原圖的行距
    # 沒有框線（不給格子右緣）時只量到最長那一行：b 是最長的，a 右邊的空間放得下「harvest」，一樣分段
    groups = _cell_groups([a, b, c])
    assert len(groups) == 2


# ---------------------------------------------------------------- ⑤ 儲存格的字級要放得進原圖的寬度


def _styled_par(text: str, size: float, source):
    from mortise.artifacts import Color, FontChoice, Provenance, StyledParagraph, StyledRun, measured

    font = FontChoice(family=measured("Liberation Sans", 0.8, Provenance.MEASURED, "t"), verification_family="Liberation Sans", is_substituted=False)
    run = StyledRun(text=text, font=font, size_pt=measured(size, 0.5, source, "t"), color=Color(r=0, g=0, b=0))
    return StyledParagraph(id="p", runs=[run], source_line_count=1)


def test_fit_cell_paragraph_shrinks_measured_size_to_source_width():
    from mortise.artifacts import Provenance
    from mortise.exporters.docx_common import text_width_pt
    from mortise.stages.s5_settings import _fit_cell_paragraph

    text = "harvest bulb tools watering shed"
    true_w = text_width_pt(text, "Liberation Sans", 8.0)
    if true_w is None:
        pytest.skip("伺服器上找不到 Liberation Sans")
    page_w = 600.0
    ln = NS(text=text, quad=NS(width=true_w / page_w), runs=[NS(font_size=NS(source=Provenance.MEASURED))])
    c = {"size_snap_step_pt": 0.5, "table_fit_width_tol": 0.05, "table_fit_min_scale": 0.5}
    sp = _fit_cell_paragraph(_styled_par(text, 12.0, Provenance.MEASURED), [ln], [], 300.0, page_w, c)
    assert 7.5 <= sp.runs[0].size_pt.value <= 8.5  # 量到 12 pt（多了五成）→ 依原圖這一行的寬縮回約 8 pt（容許 5% 與 0.3 個字寬的餘裕）
    assert sp.runs[0].size_pt.source == Provenance.MEASURED
    # 格子的可用寬度比原圖這一行窄時，以格子為準
    sp = _fit_cell_paragraph(_styled_par(text, 12.0, Provenance.MEASURED), [ln], [], 0.8 * true_w, page_w, c)
    assert text_width_pt(text, "Liberation Sans", sp.runs[0].size_pt.value) <= 0.8 * true_w + 1e-6
    # 原生 PDF 的精確字級不動
    ln_exact = NS(text=text, quad=NS(width=true_w / page_w), runs=[NS(font_size=NS(source=Provenance.EXACT))])
    sp = _fit_cell_paragraph(_styled_par(text, 12.0, Provenance.EXACT), [ln_exact], [], 300.0, page_w, c)
    assert sp.runs[0].size_pt.value == 12.0
    # 字太少（列號）不用寬度判斷：字框貼著筆畫，量不到左右留白
    one = NS(text="1", quad=NS(width=2.0 / page_w), runs=[NS(font_size=NS(source=Provenance.MEASURED))])
    sp = _fit_cell_paragraph(_styled_par("1", 9.0, Provenance.MEASURED), [one], [], 40.0, page_w, c)
    assert sp.runs[0].size_pt.value == 9.0
    assert math.isfinite(sp.runs[0].size_pt.value)


def test_cell_top_margin_puts_first_baseline_where_measured_for_any_font():
    """靠上對齊的量測儲存格：上邊距 + 字型上緣 × 字級 = 量到的第一行基線，換字型（上緣不同）基線也不動。
    截圖表格實測：上邊距照文字框上緣量時，格子改用正確的 Liberation Sans，字比原圖高約 4 pt（Loma 的上緣高 3.4 pt，剛好蓋掉誤差）。"""
    from mortise.artifacts import Color, FontChoice, Provenance, StyledParagraph, StyledRun, measured
    from mortise.stages.s5_settings import _font_extent, _top_margin_from_baseline

    page_w, cell_top, size = 600.0, 200.0, 14.0
    base_y = 239.4  # 第一行基線（pt）
    ln = NS(baseline=(NS(x=0.1, y=base_y / page_w), NS(x=0.3, y=base_y / page_w)), quad=NS(bbox=(0.1, 226.0 / page_w, 0.3, 243.0 / page_w)))
    seen = []
    for fam in ("Liberation Sans", "Loma", "DejaVu Sans"):
        ext = _font_extent(fam)
        if ext is None:
            continue
        font = FontChoice(family=measured(fam, 0.8, Provenance.MEASURED, "t"), verification_family=fam, is_substituted=False)
        sp = StyledParagraph(id="p", runs=[StyledRun(text="Mug", font=font, size_pt=measured(size, 0.5, Provenance.MEASURED, "t"), color=Color(r=0, g=0, b=0))])
        m = _top_margin_from_baseline(sp, ln, cell_top, 260.0, page_w)
        assert m is not None
        assert abs(cell_top + m + ext[0] * size - base_y) < 1e-6  # 輸出器放第一行基線的位置 = 量到的基線
        seen.append(m)
        # 文字框超出格子（含了格線或別列的筆畫）：基線不可靠，不換算
        tall = NS(baseline=ln.baseline, quad=NS(bbox=(0.1, 226.0 / page_w, 0.3, 262.4 / page_w)))
        assert _top_margin_from_baseline(sp, tall, cell_top, 260.0, page_w) is None
    if len(seen) < 2:
        pytest.skip("伺服器上的字型不夠比較")
    assert max(seen) - min(seen) > 1.0  # 不同字型的上緣不同，邊距跟著變，基線才會落在同一個位置


def test_word_cell_top_margin_matches_pdf_baseline():
    """Word（LibreOffice）的格子：固定行高時第一行基線在「上邊距 + 0.8 × 行高」；
    寫進 Word 的上邊距要換算成和可編輯 PDF（上邊距 + PDF 內嵌字型的 hhea 上緣 × 字級）同一條基線。
    PDF 內嵌的字型和寫進 Word 的字型常常不同（例如 Loma 與 Arial）：上緣要用 PDF 的字型算，不能用 Word 的。"""
    from mortise.artifacts import Color, FontChoice, LineSpacing, LineSpacingMode, Provenance, StyledCell, StyledParagraph, StyledRun, measured
    from mortise.exporters.docx_common import _cell_top_margin, font_ascent_em

    pdf_font, word_font = "Loma", "Liberation Sans"
    asc, asc_word = font_ascent_em(pdf_font), font_ascent_em(word_font)
    if asc is None or asc_word is None:
        pytest.skip("伺服器上找不到 Loma 或 Liberation Sans")
    font = FontChoice(family=measured(pdf_font, 0.8, Provenance.MEASURED, "t"), verification_family=pdf_font, is_substituted=False)
    run = StyledRun(text="Mug", font=font, size_pt=measured(10.0, 0.5, Provenance.MEASURED, "t"), color=Color(r=0, g=0, b=0))
    ls = measured(LineSpacing(mode=LineSpacingMode.EXACT, value=12.0), 0.6, Provenance.MEASURED, "t")
    sp = StyledParagraph(id="p", runs=[run], line_spacing=ls)
    ctx = NS(font_name=lambda f, record=False: word_font)  # Word 寫的是別的字型
    cell = StyledCell(row=0, col=0, paragraphs=[sp], margins_pt=[3.0, 0.0, 0.0, 0.0])
    m = _cell_top_margin(cell, ctx)
    assert abs((m + 0.8 * 12.0) - (3.0 + asc * 10.0)) < 1e-6  # 兩邊的第一行基線落在同一個位置（PDF 那邊用 Loma 的上緣）
    assert abs(asc - asc_word) * 10.0 > 1.0  # 兩個字型的上緣真的不同，用錯字型會差 1 pt 以上
    # 靠中、靠下對齊不換算
    assert _cell_top_margin(cell.model_copy(update={"v_align": "middle"}), ctx) == 3.0


# ---------------------------------------------------------------- ③ 只有橫線的頁面、兩欄履歷：不可變成整頁圖片


def _recognize(png: Path, tmp: Path):
    """①②③（不用 AI）跑一張影像，回傳 ③ 的 ElementList。"""
    from mortise.config import Config
    from mortise.pipeline.store import Store
    from mortise.stages import s1_input, s2_page, s3_recognize

    cfg = Config.load()
    st = Store(tmp / "store")
    doc = s1_input.run(png, png.name, Intent(outputs=[OutputFormat.PDF]), cfg, st)
    spec = s2_page.run(doc, 0, cfg, [], st)
    return s3_recognize.run(doc, spec, cfg, [], st, ai=None)


def _photo_of(pdf, kind: str, seed: int, tmp: Path) -> Path:
    img, _ = S.render_pdf_page(pdf, 0, 150.0)
    out = S.degrade(img, kind, seed, 1.0)[0]
    png = tmp / f"{kind}_{seed}.png"
    Image.fromarray(out).save(png)
    return png


def _rules_only_scene():
    """白紙上：三線表（上、表頭下、下三條等長橫線，中間 4 列 × 3 欄的字，沒有直線），下面兩段文字之間各有一條分隔線。
    回傳（影像、文字遮罩、文字框）。"""
    H, W = 1100, 850
    img = np.full((H, W, 3), 245, np.uint8)
    quads = []
    for y in (300, 340, 450):
        cv2.rectangle(img, (100, y), (750, y + 1), (30, 30, 30), -1)
    for y in range(352, 440, 22):
        for x in (110, 330, 560):
            cv2.putText(img, "Abc 123", (x, y + 14), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (40, 40, 40), 1, cv2.LINE_AA)
            quads.append(np.array([[x, y], [x + 120, y], [x + 120, y + 16], [x, y + 16]], float))
    for y in (620, 760):
        cv2.rectangle(img, (100, y), (750, y + 1), (30, 30, 30), -1)
        for j in range(3):
            yy = y + 30 + 22 * j
            cv2.putText(img, "Lorem ipsum dolor sit amet consectetur", (100, yy + 14), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (40, 40, 40), 1, cv2.LINE_AA)
            quads.append(np.array([[100, yy], [460, yy], [460, yy + 16], [100, yy + 16]], float))
    mask = np.zeros((H, W), np.uint8)
    for q in quads:
        cv2.fillPoly(mask, [q.astype(np.int32)], 255)
    return img, mask > 0, quads


def test_horizontal_rules_without_columns_never_make_a_ruled_table():
    """只有橫線、沒有直線（三線表、段落之間的分隔線）：不可做成「有框、卻沒有直線」的表格
    （曾經這樣做，③ 組表格時取第一條直線就出錯，整頁變成一張圖片）。三線表裡的字交給無框表格偵測，橫線留成線條。"""
    from mortise.recognition.regions import find_regions
    from mortise.stages.s3_image_line import _table

    img, mask, quads = _rules_only_scene()
    regs = find_regions(img, mask, text_quads=quads)
    tables = [r for r in regs if r.kind == "table"]
    for r in tables:
        assert not r.table.has_ruling or (len(r.table.h_lines) >= 2 and len(r.table.v_lines) >= 2), (r.bbox, r.table.h_lines, r.table.v_lines)
        _table(1, r, img.shape[1])  # ③ 組表格不可出錯
    # 三線表中間的字成為一張 3 欄的表格；兩段文字之間的分隔線不是表格
    assert len(tables) == 1 and len(tables[0].table.v_lines) - 1 == 3, [(r.bbox, len(r.table.v_lines)) for r in tables]
    assert 300 <= tables[0].bbox[1] and tables[0].bbox[3] <= 452
    # 五條橫線都留成線條（形狀）
    assert len([r for r in regs if r.kind == "shape" and r.bbox[3] - r.bbox[1] <= 4 and r.bbox[2] - r.bbox[0] >= 600]) == 5


def test_two_column_cv_photo_is_recognized_not_a_whole_page_image(tmp_path):
    """兩欄履歷（tests/fixtures 的虛構履歷）翻拍：欄與欄之間的分隔橫線不可讓 ③ 出錯、整頁變成圖片（曾經 0 行字、整頁一張圖）。
    同一張合成照片實測：修好後 52 行字、沒有表格。"""
    el = _recognize(_photo_of(str(Path(__file__).parents[1] / "fixtures" / "cv_two_column.pdf"), "photo", 9602, tmp_path), tmp_path)
    assert not [n for n in el.notes if "影像辨識失敗" in n], el.notes
    assert el.production_line.value == "image" and len(el.texts) >= 40
    for t in el.table_regions:
        assert not t.ruled or (len(t.h_lines) >= 2 and len(t.v_lines) >= 2)


# ---------------------------------------------------------------- ③ 模糊照片：格子裡的字 OCR 沒認出來時，格線兩側變吵


def test_blurry_photo_table_keeps_inner_row_rules(tmp_path):
    """模糊翻拍的課表，OCR 只認出 16 行字（格子裡的字大多沒認出來，沒有文字框可以扣掉）：內部橫線兩側的「忙碌比例」0.39–0.52，
    超過一般門檻 0.35。這些線穿過好幾條直線、兩頭剛好停在外框上，仍要算數，找到完整的 14 列 × 4 欄
    （只用一般門檻時只剩 1 列 × 3 欄）。"""
    el = _recognize(_photo_of(S.table_page_pdf(seed=_TABLE_SEED, rows=_ROWS), "photo", 9302, tmp_path), tmp_path)
    ruled = [t for t in el.table_regions if t.ruled]
    assert len(ruled) == 1, [(len(t.h_lines), len(t.v_lines)) for t in el.table_regions]
    assert (len(ruled[0].h_lines) - 1, len(ruled[0].v_lines) - 1) == (_ROWS + 1, 4)


def _dense_zebra_pdf(row_h: float = 17.0, rows: int = 18) -> bytes:
    """虛構的會員名冊：5 欄、列高 17 pt 的密集格線表格，表頭淡藍、內文隔列淡灰（斑馬紋），表格下方一段文字。"""
    import io

    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    W, H = A4
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4, invariant=1)
    c.setFont("Helvetica-Bold", 14)
    c.drawString(56, H - 66, "Membership Renewals 2031")
    xs = [56, 104, 250, 346, 448, 539]
    ys = [86, 104] + [104 + row_h * k for k in range(1, rows + 1)]
    c.setFillColorRGB(0.82, 0.86, 0.92)
    c.rect(xs[0], H - ys[1], xs[-1] - xs[0], ys[1] - ys[0], stroke=0, fill=1)
    c.setFillColorRGB(0.93, 0.93, 0.93)
    for r in range(2, rows + 1, 2):
        c.rect(xs[0], H - ys[r + 1], xs[-1] - xs[0], ys[r + 1] - ys[r], stroke=0, fill=1)
    c.setFillColorRGB(0, 0, 0)
    c.setLineWidth(0.6)
    for x in xs:
        c.line(x, H - ys[0], x, H - ys[-1])
    for y in ys:
        c.line(xs[0], H - y, xs[-1], H - y)
    first = ["Avery", "Blake", "Casey", "Devon", "Emery", "Finley", "Harper", "Jordan", "Kendall", "Logan", "Morgan", "Parker", "Quinn", "Riley", "Sawyer", "Taylor", "Rowan", "Skyler"]
    last = ["Lantern", "Copper", "Meadow", "Willow", "Harbor", "Summit", "Cedar", "Beacon", "Timber"]
    plans = ["Family", "Single", "Student", "Senior"]
    for r in range(rows + 1):
        for k in range(5):
            if r == 0:
                s = ["No.", "Member", "Joined", "Plan", "Fee"][k]
                c.setFont("Helvetica-Bold", 8.5)
            else:
                i = r - 1
                s = [f"{1040 + i}", f"{first[i % 18]} {last[(i * 4) % 9]}", f"{(i * 7) % 27 + 1:02d}/{(i * 5) % 11 + 1:02d}/20{18 + i % 12}", plans[i % 4], f"{15 + (i * 13) % 100}.{(i * 29) % 99:02d}"][k]
                c.setFont("Helvetica", 8.0)
            base = H - (ys[r] + 3.5 + 8 * 0.9)
            if k == 4 and r:
                c.drawRightString(xs[k + 1] - 3.5, base, s)
            else:
                c.drawString(xs[k] + 3.5, base, s)
    c.setFont("Helvetica", 9)
    for j in range(3):
        c.drawString(56, H - (ys[-1] + 30 + 12.5 * j), "harbor meadow quartz signal velvet canyon orchard timber beacon summit willow anchor"[: 90 - 7 * j])
    c.showPage()
    c.save()
    return buf.getvalue()


def test_blurry_dense_table_text_does_not_become_a_fake_grid(tmp_path):
    """很模糊的密集表格翻拍（OCR 幾乎全部漏認）：字連成的短線、前景裡的細線不可湊成一張 17 列 × 43 欄的假格線表格
    （同一張合成照片，前景路線的線沒做兩側與覆蓋檢查時曾經如此；真正的表格是 19 列 × 5 欄）。"""
    el = _recognize(_photo_of(_dense_zebra_pdf(), "photo", 9106, tmp_path), tmp_path)
    for t in el.table_regions:
        assert len(t.v_lines) - 1 <= 6 and len(t.h_lines) - 1 <= 20, (len(t.h_lines), len(t.v_lines))


# ---------------------------------------------------------------- ⑤ 圖層：表格裡的色塊不可蓋住表格的字


def test_lift_tables_puts_table_above_shapes_inside_it():
    """量測產線：九成以上落在表格範圍裡的形狀、圖片（斑馬紋、陰影）圖層比表格高時，表格提到它們上面；表格外、只壓到一半的不動。"""
    from mortise.artifacts import Box, StyledShape, StyledTable
    from mortise.stages.s5_settings import _lift_tables

    tb = StyledTable(id="t", box=Box(x=100.0, y=100.0, w=300.0, h=200.0), z=10, col_widths_pt=[300.0], row_heights_pt=[200.0], cells=[])
    inside = StyledShape(id="a", box=Box(x=101.0, y=120.0, w=298.0, h=20.0), z=14, geometry="rect")
    line = StyledShape(id="l", box=Box(x=100.0, y=150.0, w=300.0, h=0.0), z=16, geometry="line")  # 高度 0 的線條
    half = StyledShape(id="h", box=Box(x=300.0, y=120.0, w=200.0, h=20.0), z=30, geometry="rect")  # 一半在表格外
    out = _lift_tables([tb], [inside, line, half])[0]
    assert out.z == 17
    below = StyledShape(id="b", box=Box(x=101.0, y=120.0, w=50.0, h=20.0), z=5, geometry="rect")
    assert _lift_tables([tb], [below])[0].z == 10  # 本來就在表格下面的不用動


def test_zebra_table_screenshot_text_not_hidden_by_row_fills(tmp_path):
    """斑馬紋表格的截圖：③ 把隔列的底色找成色塊，圖層比表格高；可編輯 PDF 裡表格的字不可被底色蓋住
    （同一張合成截圖，修之前 340 個字有 176 個看不到）。字看不看得到：輸出 PDF 畫成影像，字框裡的明暗差要有 40 以上。"""
    from mortise.pipeline import Pipeline

    pdf = _dense_zebra_pdf(row_h=24.0, rows=11)
    png = _photo_of(pdf, "screenshot", 9006, tmp_path)
    pipe = Pipeline(tmp_path / "job")
    pipe.start(png, png.name, Intent(outputs=[OutputFormat.PDF]))
    pipe.run()
    pg = pipe.store.load("s5/styled_doc", StyledDoc).pages[0]
    assert len(pg.tables) == 1
    t = pg.tables[0]
    doc = pdfium.PdfDocument(str(pipe.output_path("pdf")))
    try:
        p = doc[0]
        _, h = p.get_size()
        im = np.asarray(p.render(scale=3.0).to_pil().convert("L"), np.float32)
        tp = p.get_textpage()
        n = hidden = 0
        for i in range(tp.count_chars()):
            if not tp.get_text_range(i, 1).strip():
                continue
            l, b, r, top = tp.get_charbox(i)
            cx, cy = (l + r) / 2, h - (b + top) / 2
            if not (t.box.x <= cx <= t.box.x + t.box.w and t.box.y <= cy <= t.box.y + t.box.h):
                continue
            n += 1
            patch = im[int((h - top) * 3) : int(math.ceil((h - b) * 3)) + 1, int(l * 3) : int(math.ceil(r * 3)) + 1]
            hidden += patch.size == 0 or float(patch.max() - patch.min()) < 40
    finally:
        doc.close()
    assert n >= 200
    assert hidden <= 0.02 * n, (hidden, n)


# ---------------------------------------------------------------- ⑥ Word 與可編輯 PDF：儲存格的字落在同一條基線、不多折行


def _cross_export_table():
    """合成一張表：左欄 Loma 14 pt 靠上對齊（可編輯 PDF 內嵌 Loma，Word 寫別的字型），右邊三格是剛好放得下的短字
    （置中「Q2」、靠右「2030」、置中「Central」：⑤ 量到的邊距讓字剛好佔滿可用寬度）。"""
    from mortise.artifacts import Align, Box, Color, FontChoice, Provenance, StyledCell, StyledDoc, StyledPage, StyledParagraph, StyledRun, StyledTable, TargetMode, measured
    from mortise.artifacts.common import exact
    from mortise.exporters.docx_common import text_width_pt

    def run(text, fam, size, bold=False):
        f = FontChoice(family=measured(fam, 0.8, Provenance.MEASURED, "t"), verification_family=fam, is_substituted=False)
        return StyledRun(text=text, font=f, size_pt=measured(size, 0.6, Provenance.SNAPPED, "t"), bold=bold, color=Color(r=0, g=0, b=0))

    def par(pid, r, align):
        return StyledParagraph(id=pid, runs=[r], align=align, source_line_count=1)

    cols = [150.0, 40.0, 60.0, 70.0]
    cells = [StyledCell(row=0, col=0, paragraphs=[par("a", run("Filter coffee", "Loma", 14.0), Align.LEFT)], v_align="top", margins_pt=[2.0, 1.0, 0.0, 1.0])]
    w = text_width_pt("Q2", "Liberation Sans", 8.5, True)
    cells.append(StyledCell(row=0, col=1, paragraphs=[par("b", run("Q2", "Liberation Sans", 8.5, True), Align.CENTER)], v_align="middle", margins_pt=[0, (40 - w) / 2, 0, (40 - w) / 2]))
    w = text_width_pt("2030", "Liberation Sans", 9.0)
    cells.append(StyledCell(row=0, col=2, paragraphs=[par("c", run("2030", "Liberation Sans", 9.0), Align.RIGHT)], v_align="middle", margins_pt=[0, 2.0, 0, 60 - w - 2.0]))
    w = text_width_pt("Central", "Liberation Sans", 11.0)
    cells.append(StyledCell(row=0, col=3, paragraphs=[par("d", run("Central", "Liberation Sans", 11.0), Align.CENTER)], v_align="middle", margins_pt=[0, (70 - w) / 2, 0, (70 - w) / 2]))
    cells.append(StyledCell(row=1, col=0, paragraphs=[par("e", run("Hot chocolate", "Loma", 14.0), Align.LEFT)], v_align="top", margins_pt=[3.0, 1.0, 0.0, 1.0]))
    # 最後一列靠下對齊：同一列的下邊距各不相同（2、5、3 pt），字型也不同
    cells.append(StyledCell(row=2, col=0, paragraphs=[par("f", run("Homework", "Loma", 14.0), Align.LEFT)], v_align="bottom", margins_pt=[0.0, 1.0, 2.0, 1.0]))
    cells.append(StyledCell(row=2, col=1, paragraphs=[par("g", run("Go", "Loma", 11.0), Align.LEFT)], v_align="bottom", margins_pt=[0.0, 1.0, 5.0, 1.0]))
    cells.append(StyledCell(row=2, col=2, paragraphs=[par("h", run("Films", "Liberation Sans", 12.0), Align.LEFT)], v_align="bottom", margins_pt=[0.0, 1.0, 3.0, 1.0]))
    tb = StyledTable(id="t1", box=Box(x=40.0, y=60.0, w=sum(cols), h=86.0), z=1, col_widths_pt=cols, row_heights_pt=[28.0, 28.0, 30.0], cells=cells)
    pg = StyledPage(page_index=0, width_pt=420.0, height_pt=200.0, tables=[tb])
    return StyledDoc(target_mode=exact(TargetMode.CROSS_SOURCE, "t"), source_app=exact("unknown", "t"), pages=[pg])


def _baselines(pdf: Path, xs: list[float]) -> dict[str, list[float]]:
    """PDF 第一頁，依欄界 xs（pt）分欄後，每一欄裡同一條基線的字 → {那一行的字（不含空白）: [基線 y（pt，原點左上）]}。"""
    from mortise.tools.pdfium import PageReader, open_document

    doc = open_document(str(pdf))
    try:
        rd = PageReader(doc, 0)
        h = doc[0].get_size()[1]
        rows: dict[tuple[int, float], list[tuple[float, str]]] = {}
        for c in rd.chars():
            if not c.text.strip():
                continue
            x, y = c.origin[0], h - c.origin[1]
            col = sum(1 for v in xs if v <= x)
            key = next((k for k in rows if k[0] == col and abs(k[1] - y) < 0.3), (col, y))
            rows.setdefault(key, []).append((x, c.text))
        out: dict[str, list[float]] = {}
        for (_, y), chars in rows.items():
            out.setdefault("".join(t for _, t in sorted(chars)), []).append(y)
        return out
    finally:
        doc.close()


def test_word_and_pdf_table_cells_share_baselines_and_do_not_wrap(tmp_path):
    """同一張表輸出成可編輯 PDF 與 Word（經 LibreOffice 轉 PDF）：
    - Loma 的格子兩邊第一行基線差 ≤ 1 pt（修之前 Word 用自己的字型算上緣，高了 3.4 pt）；
    - 靠下對齊、同一列下邊距不同的格子，兩邊最後一行基線差也 ≤ 1 pt（修之前 LibreOffice 整列套用最大的下邊距、又用 Word 字型的下緣，
      差 2 到 3.3 pt；截圖表格最後一列實測 Word 低 3.3 pt）；
    - 剛好放得下的短字（Q2、2030、Central）在 Word 裡不折行（修之前最後一個字掉到下一行）。"""
    from mortise.config import Config
    from mortise.exporters import docx_fixed, pdf_editable
    from mortise.exporters.docx_common import font_ascent_em
    from mortise.pipeline.store import Store
    from mortise.tools import libreoffice

    if not libreoffice.available():
        pytest.skip("需要 LibreOffice")
    if font_ascent_em("Loma") is None or font_ascent_em("Liberation Sans") is None:
        pytest.skip("伺服器上找不到 Loma 或 Liberation Sans")
    doc = _cross_export_table()
    st = Store(tmp_path / "s")
    cfg = Config.load()
    pdf = st.blob_path(pdf_editable.export(doc, "t", cfg, st).file)
    dx = st.blob_path(docx_fixed.export(doc, "t", cfg, st).file)
    word = tmp_path / "word.pdf"
    word.write_bytes(libreoffice.to_pdf(Path(dx)))
    t = doc.pages[0].tables[0]
    xs = [t.box.x + sum(t.col_widths_pt[:k]) for k in range(len(t.col_widths_pt) + 1)]
    a, b = _baselines(pdf, xs), _baselines(word, xs)
    for text in ("Filtercoffee", "Hotchocolate", "Homework", "Go", "Films"):
        assert text in a and text in b, (text, sorted(a), sorted(b))
        assert abs(a[text][0] - b[text][0]) <= 1.0, (text, a[text], b[text])
    for text in ("Q2", "2030", "Central"):
        assert text in b, (text, sorted(b))  # 整個字串在同一條基線上：沒有折行


def _word_baselines(pdf: Path, word: str) -> list[float]:
    """PDF 第一頁裡每一個 word 的基線 y（pt，原點左上）：依字的順序找連續相同的字。"""
    from mortise.tools.pdfium import PageReader, open_document

    doc = open_document(str(pdf))
    try:
        h = doc[0].get_size()[1]
        cs = [c for c in PageReader(doc, 0).chars() if c.text.strip()]
        out = []
        for k in range(len(cs) - len(word) + 1):
            if "".join(c.text for c in cs[k:k + len(word)]) == word:
                out.append(h - cs[k].origin[1])
        return out
    finally:
        doc.close()


def test_borderless_screenshot_last_row_on_its_baseline_in_pdf_and_word(tmp_path):
    """無框表格的截圖（tests/fixtures 的虛構咖啡館）：課表最後一列的列界切在字的下伸筆畫上，⑤ 量成靠下對齊，
    輸出器把字墊高一個字型下緣（Loma 0.44 em，14 pt 約 6 pt），修之前可編輯 PDF 的字比原圖高 3.7 pt；Word 也要和 PDF 落在同一條基線。
    判斷用相對位置（不受頁面大小推斷影響）：最後一列與上一列的基線距離，要等於原稿的列距 × 頁面縮放（差 ≤ 1.5 pt），Word 與 PDF 互差 ≤ 1 pt。"""
    from mortise.pipeline import Pipeline
    from mortise.tools import libreoffice

    if not libreoffice.available():
        pytest.skip("需要 LibreOffice")
    src = Path(__file__).parents[1] / "fixtures" / "borderless_tables.pdf"
    png = _photo_of(str(src), "screenshot", 9401, tmp_path)
    pipe = Pipeline(tmp_path / "job")
    pipe.start(png, png.name, Intent(outputs=[OutputFormat.PDF, OutputFormat("docx_fixed")]))
    pipe.run()
    pdf = pipe.output_path("pdf")
    word = tmp_path / "word.pdf"
    word.write_bytes(libreoffice.to_pdf(pipe.output_path("docx_fixed")))
    src_doc = pdfium.PdfDocument(str(src))
    src_w = src_doc[0].get_size()[0]
    src_doc.close()
    out_w = pipe.store.load("s5/styled_doc", StyledDoc).pages[0].width_pt
    want = (_word_baselines(src, "16:00")[0] - _word_baselines(src, "14:00")[0]) * out_w / src_w
    for out in (pdf, word):
        got = _word_baselines(out, "16:00")[0] - _word_baselines(out, "14:00")[0]
        assert abs(got - want) <= 1.5, (out.name, round(got, 2), round(want, 2))
    for text in ("16:00", "Homework", "Films"):
        a, b = _word_baselines(pdf, text), _word_baselines(word, text)
        assert a and b and abs(a[0] - b[0]) <= 1.0, (text, a, b)
