"""頁面大小不影響斷行與版心（尺度不變性）的輸出器回歸測試（合成資料，不需要 LibreOffice）。

  1. PowerPoint：同一個框裡只有「下一個字會被拉上來」的那一段設段落右邊界（marR），其他段明寫 0
     （LibreOffice 匯入時，沒寫 marR 的段落會沿用前一段的右邊界）。
  2. Word 可重排：照內容推算的邊界不再至少 18 pt：內容離紙邊很近時（照片裁得貼近紙邊），邊界就照內容，版心不會被撐窄。
  3. SVG 驗證：resvg 算出來的影像高度和頁高換成的像素差 1、2 列時補齊或裁掉，差更多不動。
"""

from __future__ import annotations

import io
import zipfile

from lxml import etree
from PIL import Image

from mortise.artifacts import Align, Box, Color, FontChoice, StyledDoc, StyledPage, StyledParagraph, StyledRun, StyledTextBox, Style, TargetMode
from mortise.artifacts.common import Role, exact
from mortise.config import Config
from mortise.exporters import docx_flow, pptx
from mortise.exporters.docx_common import q
from mortise.exporters.wrap_window import EPS_PT, window, wrap_starts
from mortise.pipeline.store import Store
from mortise.verify.svg_target import _fit_height

W = "test@1"
FAM = "DejaVu Sans"
TEXT = "The quarterly review covers orders, returns and the new archive service in plain words for every reader."


def run(text, size=12.0) -> StyledRun:
    font = FontChoice(family=exact(FAM, W), verification_family=FAM, is_substituted=False)
    return StyledRun(text=text, font=font, size_pt=exact(size, W), color=Color(r=20, g=20, b=20))


def para(pid, text, size=12.0) -> StyledParagraph:
    return StyledParagraph(id=pid, runs=[run(text, size)], align=Align.LEFT, source_line_count=2, style_id="S1", role=Role.BODY)


def make_doc(boxes, width=595.0, height=842.0) -> StyledDoc:
    page = StyledPage(page_index=0, width_pt=width, height_pt=height, text_boxes=boxes, reading_order=[b.id for b in boxes])
    styles = [Style(id="S1", name="內文", font_family=FAM, size_pt=12.0, bold=False, italic=False, color=Color(r=20, g=20, b=20), usage_count=10)]
    return StyledDoc(target_mode=exact(TargetMode.CROSS_SOURCE, W), source_app=exact("unknown", W), pages=[page], styles=styles)


def _pull_up_width(p: StyledParagraph, ref: float):
    starts = wrap_starts(p.runs, ref + EPS_PT, 0.0)
    if starts is None:
        return None
    return window([(p.runs, 0.0, starts)], 40.0)


def test_pptx_right_margin_only_on_the_paragraph_that_would_pull_up(tmp_path):
    first = para("p-a", TEXT)
    got = _pull_up_width(first, 200.0)
    if got is None:
        import pytest

        pytest.skip(f"伺服器上找不到 {FAM}")
    # 原圖的行數＝在 200 pt 斷出來的行數（PowerPoint 的斷行安全只處理照原圖行數斷行的段落，見 pptx._break_safe_box）
    first = first.model_copy(update={"source_line_count": len(wrap_starts(first.runs, 200.0 + EPS_PT, 0.0))})
    lo, hi = got
    assert hi - lo > 1.0
    slack = 1.0
    w = hi + 0.5  # 扣掉餘裕（PDF、SVG 斷行用的寬度）落在範圍裡，加上餘裕後超過「下一個字被拉上來」的寬度
    box = StyledTextBox(id="box", box=Box(x=40.0, y=40.0, w=w, h=120.0), z=1, paragraphs=[first, para("p-b", "Short line.")], wrap=True)
    degradations: list = []
    right = pptx.break_safe(make_doc([box]), slack, degradations)
    assert set(right) == {"p-a"}
    assert 0.0 < right["p-a"] < 1.5  # 只縮到剛好不會拉上來（hi 的 0.25% 以內）
    assert w - right["p-a"] < hi
    # 寫出來的檔案：第一段有 marR，第二段明寫 0
    cfg = Config.load()
    cfg.data.setdefault("settings", {})["box_width_slack_pt"] = slack
    store = Store(tmp_path / "store")
    out = pptx.export(make_doc([box]), "deck", cfg, store)
    with zipfile.ZipFile(io.BytesIO(store.read_blob(out.file))) as z:
        root = etree.fromstring(z.read("ppt/slides/slide1.xml"))
    ns = {"a": "http://schemas.openxmlformats.org/drawingml/2006/main"}
    marr = [p.find("a:pPr", ns).get("marR") if p.find("a:pPr", ns) is not None else None for p in root.iterfind(".//a:p", ns)]
    assert len(marr) == 2 and int(marr[0]) > 0 and marr[1] == "0", marr


def test_flow_margin_follows_content_near_the_paper_edge(tmp_path):
    near = StyledTextBox(id="near", box=Box(x=8.0, y=10.0, w=560.0, h=40.0), z=1, paragraphs=[para("p-near", TEXT, 11.0)], wrap=True)
    store = Store(tmp_path / "store")
    out = docx_flow.export(make_doc([near]), "doc", Config.load(), store)
    with zipfile.ZipFile(io.BytesIO(store.read_blob(out.file))) as z:
        root = etree.fromstring(z.read("word/document.xml"))
    mar = root.find(f".//{q('w:sectPr')}/{q('w:pgMar')}")
    left = int(mar.get(q("w:left"))) / 20.0
    top = int(mar.get(q("w:top"))) / 20.0
    assert left < 12.0, left  # 以前至少 18 pt：版心被撐窄、整頁重新換行
    assert top < 18.0, top


def test_svg_render_height_matches_page_pixels():
    im = Image.new("RGBA", (100, 141), (255, 255, 255, 255))
    assert _fit_height(im, 142).size == (100, 142)  # 差 1 列：補上（重複最後一列）
    assert _fit_height(im, 140).size == (100, 140)  # 多 1 列：裁掉
    assert _fit_height(im, 150).size == (100, 141)  # 差太多：不動（不是取整造成的）
    assert _fit_height(im, 142).getpixel((5, 141)) == (255, 255, 255, 255)
