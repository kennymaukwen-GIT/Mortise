"""頁面大小不影響⑦分數（尺度不變性）。

同一張合成截圖（tests/fixtures/slide_basic.pdf 這份虛構投影片畫成 96 dpi 的圖片），①到④只跑一次，
再把頁面大小改成 0.71、1、1.41 倍（等於使用者在②修正頁面大小），各跑一次⑤⑥⑦：
可編輯 PDF 與 Word（版面固定）的⑦分數，最大減最小不超過 0.02。

為什麼：照片和截圖的頁面大小是推定的，推錯或使用者改了，內容本身（字、位置、斷行）都沒有變，
分數卻曾經隨頁面大小跳動（⑦的渲染解析度跟著頁面 pt 數走、⑤字級吸附的方向不同、Word 半點字級擠掉行尾的字），
修好以後這個測試防止退回去。沒有 LibreOffice 時 Word 那一項跳過。"""

from __future__ import annotations

from pathlib import Path

import pytest

from mortise.artifacts import ElementList, Intent, Layout, OutputFormat, PageSpec, SourceDoc
from mortise.config import Config
from mortise.pipeline import Pipeline
from mortise.stages import s5_settings, s6_export, s7_verify
from mortise.tools import libreoffice
from mortise.tools import pdfium as pdf

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
KS = (0.71, 1.0, 1.41)
MAX_SPREAD = 0.02


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    """合成截圖跑完①到④，回傳（設定、Pipeline、各階段產物）。"""
    tmp = tmp_path_factory.mktemp("scale")
    d = pdf.open_document(str(FIXTURES / "slide_basic.pdf"))
    try:
        reader = pdf.PageReader(d, 0)
        try:
            image = reader.render(96.0).convert("RGB")
        finally:
            reader.close()
    finally:
        d.close()
    png = tmp / "slide_screenshot.png"
    image.save(png)
    cfg = Config.load()
    pipe = Pipeline(tmp / "job", cfg)
    pipe.start(png, png.name, Intent(outputs=[]))
    pipe.run()
    st = pipe.store
    return cfg, st, st.load("s1/source_doc", SourceDoc), st.load("s2/page-001", PageSpec), st.load("s3/page-001", ElementList), st.load("s4/layout", Layout)


def _scores(base, fmt: OutputFormat) -> dict[float, float]:
    cfg, st, doc, spec, el, layout = base
    w0 = spec.page_width_pt.value
    out = {}
    for k in KS:
        sp = spec.model_copy(update={"page_width_pt": spec.page_width_pt.model_copy(update={"value": w0 * k})})
        styled = s5_settings.run(doc, [sp], [el], layout, cfg, [])
        files = [s6_export.run(styled, fmt, f"scale-{k}", cfg, st)]
        report = s7_verify.run(doc, [sp], [el], layout, styled, files, cfg, st)
        out[k] = report.format_scores[fmt.value]
    return out


def _check(scores: dict[float, float]) -> None:
    spread = max(scores.values()) - min(scores.values())
    shown = "、".join(f"{k:g} 倍 {v:.3f}" for k, v in scores.items())
    assert spread <= MAX_SPREAD, f"只改頁面大小，⑦分數就差了 {spread:.3f}（{shown}）"


def test_editable_pdf_score_does_not_depend_on_page_size(base):
    _check(_scores(base, OutputFormat.PDF))


@pytest.mark.skipif(not libreoffice.available(), reason="沒有 LibreOffice：Word 要經 LibreOffice 渲染才能評分")
def test_word_fixed_score_does_not_depend_on_page_size(base):
    _check(_scores(base, OutputFormat.DOCX_FIXED))
