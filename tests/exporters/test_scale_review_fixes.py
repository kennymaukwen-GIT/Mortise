"""頁面大小不影響分數（尺度不變性）審查後的修正：單元測試（合成資料，不需要 LibreOffice）。

  1. Word 斷行安全寬度：斷行位置照⑤的字寬（原圖的斷行）找，寬度範圍照寫入的半點字級、整數 twip 字距算。
  2. ⑤照原圖斷行加寬：範圍全開時也會加寬，加寬後照原圖斷行。
  3. ⑤字級吸附：使用者改了頁面大小時在基準頁寬的尺度吸附；表格框線預設粗細跟著使用者的縮放比例、最細 0.25 pt。
  4. ⑦基準頁寬：沒改尺寸時渲染解析度不變（300 dpi 掃描在原尺寸仍是 300 dpi 的尺）；改尺寸時渲染的像素數不變，大照片有上限。
  5. ⑦逐行比對：一到三個字的短行，別的字疊上來時要算疊字；只是畫得比較粗不算。
  6. 成績單的端到端位置誤差：每一頁用自己的頁面比例換算。
  7. Word 可重排：推算頁邊界時，旋轉的框用旋轉後的範圍。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from mortise.artifacts import Align, Color, FontChoice, StyledDoc, StyledPage, StyledParagraph, StyledRun, TargetMode
from mortise.artifacts.common import Provenance, Role, by_user, exact, measured
from mortise.artifacts.fidelity_report import ElementReport, FidelityReport, PageReport
from mortise.config import Config
from mortise.eval.metrics import compare_end_to_end
from mortise.exporters import docx_common as DC
from mortise.exporters import docx_flow
from mortise.stages import s5_settings as s5
from mortise.stages import s7_verify as s7
from mortise.verify import lines as L

W = "test@1"
FAM = "DejaVu Sans"
TEXT = "The quarterly review covers orders, returns and the new archive service in plain words for every reader."


def _run(text: str, size: float) -> StyledRun:
    font = FontChoice(family=exact(FAM, W), verification_family=FAM, is_substituted=False)
    return StyledRun(text=text, font=font, size_pt=exact(size, W), color=Color(r=20, g=20, b=20))


def _ctx():
    page = StyledPage(page_index=0, width_pt=595.0, height_pt=842.0, text_boxes=[], reading_order=[])
    doc = StyledDoc(target_mode=exact(TargetMode.CROSS_SOURCE, W), source_app=exact("unknown", W), pages=[page], styles=[])
    return DC.make_ctx(doc, Config.load())


def _need_font(chars):
    if chars is None:
        pytest.skip(f"伺服器上找不到 {FAM}")


# ---------- 1. Word 斷行安全寬度 ----------


def test_written_chars_use_half_points_and_twips():
    ctx = _ctx()
    on_grid = StyledParagraph(id="a", runs=[_run(TEXT, 11.0)], source_line_count=1)
    off_grid = StyledParagraph(id="b", runs=[_run(TEXT, 11.27)], source_line_count=1)
    ex, wr = DC.written_chars(on_grid, ctx, FAM, exact=True), DC.written_chars(on_grid, ctx, FAM)
    _need_font(ex)
    assert sum(a for _, a in ex) == pytest.approx(sum(a for _, a in wr))  # 字級剛好在半點上：寫入的就是⑤的字寬
    ex2, wr2 = DC.written_chars(off_grid, ctx, FAM, exact=True), DC.written_chars(off_grid, ctx, FAM)
    assert [c for c, _ in ex2] == [c for c, _ in wr2]
    assert abs(sum(a for _, a in ex2) - sum(a for _, a in wr2)) > 0.05  # 11.27 pt 寫成 11.5 個半點＋整數 twip 字距：寬度不同


def _run_as(text: str, size: float, family: str) -> StyledRun:
    font = FontChoice(family=exact(family, W), verification_family=family, is_substituted=False)
    return StyledRun(text=text, font=font, size_pt=exact(size, W), color=Color(r=20, g=20, b=20))


def _token_wraps(sp, chars, starts):
    """wrap_window 的「每行第一個字」（字的序號）換成 _break_tokens 的單位序號（自動換行的那些）。"""
    index: list[int] = []
    DC._break_tokens(chars, index)
    at = {c: t for t, c in enumerate(index)}
    return {at[s] for s in starts[1:]}


def test_break_interval_keeps_the_source_breaks_not_the_rounded_ones():
    """⑤的字寬（PDF、SVG 也照它排）在 width 斷出原圖的斷行；寫入 Word 的字寬因為半點字級、整數 twip 取整差一點，
    在同一個寬度會斷在別的地方。範圍要照⑤的斷行算：在範圍中間，Word 的字寬斷出來的和⑤一樣（以前照寫入字寬的斷行算，把錯的斷行鎖住）。
    字型用寫進 Word 也是同一個字型的（Arial），只看取整的差別。"""
    from mortise.exporters.wrap_window import wrap_starts

    ctx = _ctx()
    fam = "Arial"
    sp = StyledParagraph(id="p", runs=[_run_as(TEXT, 11.27, fam)], source_line_count=4)
    wr = DC.written_chars(sp, ctx, fam)
    _need_font(wr)
    if ctx.font_name(sp.runs[0].font, context_latin=fam, record=False) != fam or wrap_starts(sp.runs, 300.0, 0.0) is None:
        pytest.skip("伺服器上找不到與 Arial 字寬相容的字型")
    t_wr = DC._break_tokens(wr)
    found = None
    for w10 in range(1500, 4500):
        w = w10 / 10
        starts = wrap_starts(sp.runs, w, 0.0)
        src = _token_wraps(sp, wr, starts)
        if src != DC._break_walk(t_wr, 0.0, width_pt=w)[3]:
            found = (w, src)
            break
    assert found is not None, "合成段落找不到取整後斷行不同的寬度"
    w, src_breaks = found
    got = DC.break_interval(sp, w, ctx, fam)
    assert got is not None and got.lo < got.hi
    assert got.lines == len(src_breaks) + 1
    mid = (got.lo + got.hi) / 2
    assert DC._break_walk(t_wr, 0.0, width_pt=mid)[3] == src_breaks  # Word 在範圍中間照原圖斷行
    assert not (got.lo <= w < got.hi)  # 原本的寬度不在範圍裡：呼叫端（_break_safe_width）會縮窄或用右縮排
    greedy = DC.break_interval(sp, w, ctx, fam, greedy=True)  # 檢查目前框寬用：Word 自己在 w 會怎麼排
    assert greedy is not None and greedy.lo <= w < greedy.hi


def test_break_interval_uses_the_settings_font_not_the_written_one():
    """⑤用的字型（DejaVu Sans）和寫進 Word 的（Arial）不同：原圖的斷行要照⑤的字型找。
    以前用寫入的字型配⑤的字級找，寫入的字型窄，排出來的斷行和⑤不同（合成資料：筆記照片 0.8 倍時一段 4 行排成 3 行，
    「that」被當成該拉上第一行，Word 版面固定 12 行換行與原圖不同）。"""
    from mortise.exporters.wrap_window import wrap_starts

    ctx = _ctx()
    sp = StyledParagraph(id="p", runs=[_run(TEXT, 11.0)], source_line_count=4)
    wr = DC.written_chars(sp, ctx, FAM)
    _need_font(wr)
    if ctx.font_name(sp.runs[0].font, context_latin=FAM, record=False) == FAM:
        pytest.skip("寫入的字型和⑤的相同：這個情況測不到")
    w = None
    for w10 in range(1500, 4500):
        starts = wrap_starts(sp.runs, w10 / 10, 0.0)
        if starts is not None and len(starts) == 4:
            w = w10 / 10 + 2.0
            break
    assert w is not None
    starts = wrap_starts(sp.runs, w, 0.0)
    src = _token_wraps(sp, wr, starts)
    t_wr = DC._break_tokens(wr)
    assert DC._break_walk(t_wr, 0.0, width_pt=w)[3] != src  # 寫入的字型窄：在同一個寬度斷在別的地方
    got = DC.break_interval(sp, w, ctx, FAM)
    assert got is not None and got.lines == len(starts)
    if got.lo < got.hi:
        assert DC._break_walk(t_wr, 0.0, width_pt=(got.lo + got.hi) / 2)[3] == src


# ---------- 2. ⑤照原圖斷行加寬 ----------


def test_fit_source_breaks_widens_when_the_window_is_fully_open():
    """原圖兩行；成品字型在原框寬差一點點排不下第一行。下一個字要很寬才會被拉上來（範圍全開）時也要加寬：
    以前框寬放在範圍正中間、又要求「加寬量不超過 0.25 個字高」，範圍全開時中間點一定超過，所以永遠不加寬。"""
    size = 12.0
    runs = [_run("Every reader gets the plain summary first, then the detailed tables follow. More soon.", size)]
    text = runs[0].text
    second = text.index("More")
    starts = [0, second]
    from mortise.exporters.wrap_window import longest_line

    lo = longest_line(runs, starts, 0.0)
    if lo is None:
        pytest.skip(f"伺服器上找不到 {FAM}")
    width = lo - 0.1  # 差 0.1 pt 排不下
    got = s5._fit_source_breaks([(runs, 0.0, starts)], width)
    assert got is not None
    assert width < got <= lo + s5._SOURCE_BREAK_PAD_EM * size + 1e-6
    assert s5._wrap_starts(runs, got + s5._WRAP_EPS_PT, 0.0) == starts


# ---------- 3. ⑤字級吸附與框線 ----------


def test_snap_size_happens_in_the_anchor_scale():
    c = Config.load().section("settings")
    src = exact(0.0143, W)  # 精確擷取（例如原生 PDF 的 8.5 pt）
    step = "s5.test"
    assert s5._snap_size(11.05, c, src, step).value == pytest.approx(11.0)  # 原尺寸的 11.05 pt：吸到 11
    # 使用者把頁面放大 1.3 倍：原本是 8.5 pt，放大後是 11.05 pt，不該在新的尺度吸到 11
    assert s5._snap_size(8.5 * 1.3, c, src, step, scale=1.3).value == pytest.approx(11.05)
    assert s5._snap_size(8.5 * 0.71, c, src, step, scale=0.71).value == pytest.approx(8.5 * 0.71)


def test_single_line_cells_get_wrap_room_without_moving_the_text():
    """格子裡都是單行的字：不決定位置的那一邊的邊距縮小 0.25 個字高（置中兩邊各半），給目標軟體的字寬差一點空間；
    原圖兩行以上的格子不動（多出的寬度可能把下一行的字拉上來）。"""
    c = Config.load().section("settings")
    room = 0.25 * 20.0

    def cell(align, lines=1):
        return [StyledParagraph(id="p", runs=[_run("2.60", 20.0)], align=align, source_line_count=lines)]

    m = [1.0, 10.0, 0.0, 10.0]
    assert s5._cell_wrap_room(cell(Align.CENTER), m, c) == pytest.approx([1.0, 10.0 - room / 2, 0.0, 10.0 - room / 2])
    assert s5._cell_wrap_room(cell(Align.RIGHT), m, c) == pytest.approx([1.0, 10.0, 0.0, 10.0 - room])
    assert s5._cell_wrap_room(cell(Align.LEFT), m, c) == pytest.approx([1.0, 10.0 - room, 0.0, 10.0])
    assert s5._cell_wrap_room(cell(Align.LEFT, lines=2), m, c) == m
    tight = [0.0, 1.0, 0.0, 1.0]
    assert s5._cell_wrap_room(cell(Align.CENTER), tight, c) == pytest.approx([0.0, 0.0, 0.0, 0.0])  # 兩邊一樣多，字仍在正中間


def test_default_table_border_follows_only_the_user_resize():
    c = Config.load().section("settings")
    assert s5._default_border_pt(595.0, 595.0, c) == pytest.approx(0.5)  # 沒改尺寸：0.5 pt（不管影像幾 dpi）
    assert s5._default_border_pt(595.0 * 2, 595.0, c) == pytest.approx(1.0)
    assert s5._default_border_pt(595.0 * 0.3, 595.0, c) == pytest.approx(0.25)  # 最細 0.25 pt
    assert s5._default_border_pt(595.0, 0.0, c) == pytest.approx(0.5)


# ---------- 4. ⑦基準頁寬 ----------


def _spec(px_w: int, px_h: int, width_pt: float, source=Provenance.INFERRED, method="full_image", corners=()):
    w = by_user(width_pt) if source == Provenance.USER else measured(width_pt, 0.9, source, W)
    return SimpleNamespace(quad_method=method, working_image_size=(px_w, px_h), page_width_pt=w, aspect_ratio=px_h / px_w,
                           source_corners=list(corners))


def _page(spec):
    w = spec.page_width_pt.value
    return SimpleNamespace(width_pt=w, height_pt=w * spec.aspect_ratio, placement=None)


def test_render_density_unchanged_without_a_resize():
    cfg = Config.load()
    scan = _spec(2550, 3300, 612.0)  # 300 dpi 的 Letter 掃描，②推定 612 pt
    assert s7.anchor_width_pt(scan, cfg) == pytest.approx(612.0)
    assert s7.natural_dpi(scan, cfg) == pytest.approx(300.0)
    assert s7.verify_dpi(100.0, _page(scan), scan, cfg) == 100.0  # 與修改前完全相同
    assert s7.tolerance_scale(100.0, _page(scan), scan, cfg) == 1.0


def test_render_pixels_do_not_depend_on_the_user_size():
    cfg = Config.load()
    px = []
    for k in (0.55, 1.0, 1.9):
        sp = _spec(1240, 1754, 595.0 * k, source=Provenance.USER)
        dpi = s7.verify_dpi(100.0, _page(sp), sp, cfg)
        px.append(round(sp.page_width_pt.value * dpi / 72.0, 6))
        assert s7.tolerance_scale(100.0, _page(sp), sp, cfg) == pytest.approx(100.0 / dpi)
    assert max(px) - min(px) < 1e-6


def test_big_photo_render_pixels_are_capped_after_a_resize():
    """1200 萬像素的照片、使用者改了尺寸：⑦以 render_dpi 畫基準頁寬，像素數不超過 anchor_max_pixels（以前跟著照片像素走，
    時間、記憶體都多一倍）。"""
    cfg = Config.load()
    cap = float(cfg.section("verify").get("anchor_max_pixels", 4_000_000))
    sp = _spec(4000, 3000, 841.0, source=Provenance.USER)
    dpi = s7.verify_dpi(100.0, _page(sp), sp, cfg)
    w_px = sp.page_width_pt.value * dpi / 72.0
    h_px = w_px * sp.aspect_ratio
    assert w_px * h_px <= cap * 1.001


def test_anchor_prefers_the_page_estimate_when_recorded():
    """②把自己推定的頁寬記在 PageSpec.estimated_width_pt（s2_page.run 記下），⑦以它為基準：使用者確認②預選的尺寸
    （頁寬相同、只是來源變成使用者）時渲染解析度不變，分數不會只因按了「確認」就變；改成別的尺寸時像素數不變。"""
    cfg = Config.load()
    for k in (1.0, 1.3):
        sp = _spec(1367, 632, 841.9 * k, source=Provenance.USER)
        sp.estimated_width_pt = 841.9
        assert s7.anchor_width_pt(sp, cfg) == pytest.approx(841.9)
        assert s7.verify_dpi(100.0, _page(sp), sp, cfg) == pytest.approx(100.0 / k)


def test_pdf_anchor_is_the_pdf_box_after_a_resize():
    cfg = Config.load()
    corners = [SimpleNamespace(x=0.0, y=0.0), SimpleNamespace(x=595.0, y=0.0)]
    sp = _spec(1241, 1754, 595.0 * 1.3, source=Provenance.USER, method="pdf_box", corners=corners)
    assert s7.anchor_width_pt(sp, cfg) == pytest.approx(595.0)


# ---------- 5. ⑦短行疊字 ----------


def _short_line(extra: float, text: str = "1"):
    chunk = L.Chunk(x0=0.0, x1=10.0, ink=1.0, found=True, ncc=0.9, mass=1.5, core_mass=1.7, extra=extra, crowded=True)
    return L.LineResult(line_id="l1", text=text, element_id="b1", box_px=(0.0, 0.0, 10.0, 14.0), font_pt=12.0, found=1.0,
                        crowded=1.0, unit_px=14.0, chunks=[chunk], ink=1.0, place_mass=1.0)


def _codes(res):
    p = dict(L.DEFAULTS)
    out = L._summarize([res], 1.0, p, "測試")
    return {i.code for i in out.issues}


def test_short_line_overlap_needs_ink_outside_the_glyph():
    assert "line_overlap" not in _codes(_short_line(extra=0.002))  # 同一個「1」畫得比較粗：多的墨跡都在筆畫上
    assert "line_overlap" in _codes(_short_line(extra=0.12))  # 「1」上疊了一個「7」：墨跡落在原本沒有筆畫的地方
    assert "line_overlap" in _codes(_short_line(extra=0.0, text="Quarterly review"))  # 長的行照舊


# ---------- 6. 成績單每頁換算 ----------


def test_end_to_end_position_error_uses_each_page_scale():
    pages = [PageReport(page_index=i, elements=[ElementReport(element_id=f"b{i}", kind="text_box", position_error_pt=1.0)]) for i in range(2)]
    rep = FidelityReport(pages=pages, overall_score=0.9)
    acc = compare_end_to_end(rep, scale={0: 1.0, 1: 3.0})
    assert acc.values["e2e_position_error_pt"] == [pytest.approx(2.0)]
    acc1 = compare_end_to_end(rep, scale=2.0)
    assert acc1.values["e2e_position_error_pt"] == [pytest.approx(2.0)]


# ---------- 7. Word 可重排的邊界 ----------


def test_flow_margin_uses_the_rotated_extent():
    box = SimpleNamespace(x=600.0, y=400.0, w=200.0, h=12.0, rotation=90.0)
    x0, y0, x1, y1 = docx_flow._extent(box)
    assert (x0, x1) == (pytest.approx(694.0), pytest.approx(706.0))  # 直排的一行字只佔 12 pt 寬
    assert (y0, y1) == (pytest.approx(306.0), pytest.approx(506.0))
    flat = SimpleNamespace(x=10.0, y=20.0, w=30.0, h=40.0, rotation=0.0)
    assert docx_flow._extent(flat) == (10.0, 20.0, 40.0, 60.0)


def _flow_doc(store, header_text: str | None, width: float):
    import io

    from PIL import Image

    from mortise.artifacts import Box, StyledTextBox

    buf = io.BytesIO()
    Image.new("RGB", (40, 30), (230, 230, 210)).save(buf, "PNG")
    bg = store.put_blob(buf.getvalue(), "image/png", "png")
    k = width / 600.0
    boxes = [StyledTextBox(id="p001-box-body", box=Box(x=40 * k, y=30 * k, w=400 * k, h=40 * k), z=1,
                           paragraphs=[StyledParagraph(id="b1", runs=[_run("Body text", 18 * k)])])]
    if header_text:
        boxes.append(StyledTextBox(id="p001-box-hdr", box=Box(x=40 * k, y=8 * k, w=200 * k, h=12 * k), z=2,
                                   paragraphs=[StyledParagraph(id="h1", runs=[_run(header_text, 9 * k)], role=Role.HEADER)]))
    page = StyledPage(page_index=0, width_pt=width, height_pt=width * 0.75, background_image=bg, text_boxes=boxes,
                      reading_order=[b.id for b in boxes])
    return StyledDoc(target_mode=exact(TargetMode.CROSS_SOURCE, W), source_app=exact("unknown", W), pages=[page], styles=[])


def _flow_xml(tmp_path, header_text, width):
    import io
    import zipfile

    from lxml import etree

    from mortise.pipeline.store import Store

    store = Store(tmp_path / f"s{int(width)}{bool(header_text)}")
    out = docx_flow.export(_flow_doc(store, header_text, width), "flow", Config.load(), store)
    z = zipfile.ZipFile(io.BytesIO(store.read_blob(out.file)))
    body = etree.fromstring(z.read("word/document.xml"))
    hdr = etree.fromstring(z.read(next(n for n in z.namelist() if n.startswith("word/header"))))
    return body, hdr


def test_background_only_header_does_not_push_the_body_down(tmp_path):
    """整頁底圖放在頁首：頁首沒有字時頁首距離 0、空段落 1pt 固定行高；
    不然本文從「36pt＋一行字高」開始，頁面越小往下推得比例越多（同一張圖換尺寸，可重排的分數跳）。"""
    w = DC.q
    for width in (300.0, 1200.0):
        body, hdr = _flow_xml(tmp_path, None, width)
        mar = body.find(f".//{w('w:pgMar')}")
        assert int(mar.get(w("w:header"))) == 0
        sp = hdr.find(f".//{w('w:pPr')}/{w('w:spacing')}")
        assert sp is not None and sp.get(w("w:lineRule")) == "exact" and int(sp.get(w("w:line"))) <= 20
        assert hdr.find(f".//{w('w:drawing')}") is not None  # 底圖還在
    # 頁首有字：照原本，距離跟著頁首字的位置，不動行高
    body, hdr = _flow_xml(tmp_path, "Header line", 600.0)
    assert int(body.find(f".//{w('w:pgMar')}").get(w("w:header"))) > 0
    assert all(s.get(w("w:lineRule")) != "exact" for s in hdr.iter(w("w:spacing")))


# ---------- 8. ⑦影像疊字要有多出來的墨跡、PowerPoint 位置分數不一刀切 ----------


def _found_line(lid: str, y0: float, dy: float, crowded: bool):
    core = 1.6 if crowded else 0.7
    chunk = L.Chunk(x0=0.0, x1=200.0, ink=1.0, found=True, ncc=0.8, mass=core, core_mass=core, dx=0.0, dy=dy, crowded=crowded)
    return L.LineResult(line_id=lid, text="This paragraph mixes words", element_id="b1", box_px=(0.0, y0, 200.0, y0 + 30.0),
                        font_pt=12.0, found=1.0, unit_px=30.0, chunks=[chunk], ink=1.0)


def test_image_overlap_needs_extra_ink():
    """下一行的一段被找到上一行的位置，但那裡的墨跡沒有變多：是影像比對找錯位置，不是疊字。"""
    a, b = _found_line("a", 0.0, 0.0, False), _found_line("b", 40.0, -38.0, False)
    L._overlaps([a, b], dict(L.DEFAULTS))
    assert a.overlap_with is None and b.overlap_with is None
    a2, b2 = _found_line("a", 0.0, 0.0, True), _found_line("b", 40.0, -38.0, False)
    L._overlaps([a2, b2], dict(L.DEFAULTS))
    assert a2.overlap_with == "b" and b2.overlap_with == "a"


def test_pptx_position_credit_is_continuous():
    assert s7._position_credit(1.48, 1.5, 0.5) == 1.0
    assert s7._position_credit(1.53, 1.5, 0.5) == pytest.approx(1.0 - 0.03 / 0.75)
    assert s7._position_credit(2.25, 1.5, 0.5) == 0.0
    assert s7._position_credit(1.6, 1.5, 0.0) == 0.0  # ramp 0：一刀切


def test_pptx_rewrap_round_also_fixes_the_first_line_offset():
    """斷行不對要加寬的同一輪也補第一行偏移：靠左補水平＋垂直，置中只補垂直；太小不補。"""
    left = SimpleNamespace(paragraphs=[SimpleNamespace(align=Align.LEFT)])
    center = SimpleNamespace(paragraphs=[SimpleNamespace(align=Align.LEFT), SimpleNamespace(align=Align.CENTER)])
    assert s7._rewrap_offset(left, 0.4, -3.5, 0.3) == [0.4, -3.5]
    assert s7._rewrap_offset(center, 2.0, -3.5, 0.3) == [0.0, -3.5]
    assert s7._rewrap_offset(center, 2.0, 0.1, 0.3) is None  # 置中的水平偏移跟著行長變，不算
    assert s7._rewrap_offset(left, 0.1, 0.1, 0.3) is None
