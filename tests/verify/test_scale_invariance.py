"""頁面大小不影響⑦分數（尺度不變性）。

同一張合成截圖（tests/fixtures/slide_basic.pdf 這份虛構投影片畫成 96 dpi 的圖片），①到④只跑一次，
再把頁面大小改成 0.71、1、1.41 倍（和使用者在②修正頁面大小一樣：頁寬記成使用者填的值），各跑一次⑤⑥⑦：
每種輸出格式的⑦分數，最大減最小不超過 0.02。也走一次真正的使用者修正單（Pipeline 重跑②到⑦），確認結果和上面一樣。

為什麼：照片和截圖的頁面大小是推定的，推錯或使用者改了，內容本身（字、位置、斷行）都沒有變，
分數卻曾經隨頁面大小跳動（⑦的渲染解析度跟著頁面 pt 數走、⑤字級吸附的方向不同、Word 半點字級擠掉行尾的字），
修好以後這個測試防止退回去。

另外兩個原尺寸的回歸測試（審查時發現修尺度問題反而讓原尺寸變差）：
  - 沒改尺寸時，⑦的渲染解析度就是 render_dpi（與修改前相同）。
  - 原生 PDF（tests/fixtures/two_column_notes.pdf，虛構的雙欄筆記）原尺寸的 Word：每一行都照原圖斷行、分數不低於修改前
    （修改前 Word 可重排 0.925；審查時退到 0.486）。
沒有 LibreOffice 時 Word、PowerPoint 那幾項跳過。"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from mortise.artifacts import ElementList, FidelityReport, Intent, Layout, OutputFormat, PageSpec, SourceDoc
from mortise.artifacts.common import Provenance, by_user
from mortise.config import Config
from mortise.pipeline import Pipeline
from mortise.pipeline.runner import user_correction
from mortise.stages import s5_settings, s6_export, s7_verify
from mortise.tools import libreoffice
from mortise.tools import pdfium as pdf

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
KS = (0.71, 1.0, 1.41)
MAX_SPREAD = 0.02
NEEDS_LO = pytest.mark.skipif(not libreoffice.available(), reason="沒有 LibreOffice：Word、PowerPoint 要經 LibreOffice 渲染才能評分")


def _screenshot(tmp_path_factory, dpi: float):
    """slide_basic.pdf 畫成 dpi 的截圖跑完①到④，回傳（設定、Store、各階段產物、工作目錄）。"""
    tmp = tmp_path_factory.mktemp(f"scale{int(dpi)}")
    d = pdf.open_document(str(FIXTURES / "slide_basic.pdf"))
    try:
        reader = pdf.PageReader(d, 0)
        try:
            image = reader.render(dpi).convert("RGB")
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
    return cfg, st, st.load("s1/source_doc", SourceDoc), st.load("s2/page-001", PageSpec), st.load("s3/page-001", ElementList), st.load("s4/layout", Layout), tmp / "job"


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    """合成截圖（96 dpi）。"""
    return _screenshot(tmp_path_factory, 96.0)


def _resized(spec: PageSpec, k: float) -> PageSpec:
    """使用者把頁寬改成 k 倍（②的使用者修正單把頁寬記成使用者填的值：來源 USER、鎖定）。"""
    return spec.model_copy(update={"page_width_pt": by_user(spec.page_width_pt.value * k, "test")})


_CACHE: dict[tuple, FidelityReport] = {}


def _report(base, fmt: OutputFormat, k: float) -> FidelityReport:
    key = (fmt, k)
    if key not in _CACHE:
        cfg, st, doc, spec, el, layout, _job = base
        sp = _resized(spec, k)
        styled = s5_settings.run(doc, [sp], [el], layout, cfg, [])
        files = [s6_export.run(styled, fmt, f"scale-{k}", cfg, st)]
        _CACHE[key] = s7_verify.run(doc, [sp], [el], layout, styled, files, cfg, st)
    return _CACHE[key]


def _scores(base, fmt: OutputFormat) -> dict[float, float]:
    return {k: _report(base, fmt, k).format_scores[fmt.value] for k in KS}


def _check(scores: dict[float, float]) -> None:
    spread = max(scores.values()) - min(scores.values())
    shown = "、".join(f"{k:g} 倍 {v:.3f}" for k, v in scores.items())
    assert spread <= MAX_SPREAD, f"只改頁面大小，⑦分數就差了 {spread:.3f}（{shown}）"


@pytest.mark.parametrize("fmt", [
    OutputFormat.PDF,
    OutputFormat.SVG,
    pytest.param(OutputFormat.DOCX_FIXED, marks=NEEDS_LO),
    pytest.param(OutputFormat.DOCX_FLOW, marks=NEEDS_LO),
    pytest.param(OutputFormat.PPTX, marks=NEEDS_LO),
], ids=lambda f: f.value)
def test_score_does_not_depend_on_page_size(base, fmt):
    _check(_scores(base, fmt))


@NEEDS_LO
def test_word_fixed_keeps_the_source_line_breaks_at_any_page_size(base):
    """Word（版面固定）：五種頁面大小，每一行都照原圖斷行（半點字級、整數 twip 字距取整後，行尾的字不會被擠下去或拉上來）。
    審查時合成照片在原尺寸有一行換錯、0.8 倍時 14 行換錯（Word 固定 0.718 → 0.527）。"""
    for k in (0.55,) + KS + (1.9,):
        rep = _report(base, OutputFormat.DOCX_FIXED, k)
        fr = next(f for f in rep.format_reports if f.format == OutputFormat.DOCX_FIXED)
        bad = [i.message for p in fr.pages for i in p.issues if i.code in ("line_rewrapped", "line_extra")]
        assert not bad, f"{k} 倍：{bad[:2]}"


@NEEDS_LO
def test_word_fixed_keeps_the_source_line_breaks_on_a_144_dpi_screenshot(tmp_path_factory):
    """144 dpi 的截圖、原尺寸（沒改尺寸）：Word（版面固定）每一行都照原圖斷行。
    審查修正途中，寫入 Word 的字寬（半點字級＋整數 twip）比⑤的字寬窄 0.16 pt，下一個字「剛好放得下」，
    斷行安全寬度反而把錯的斷行（English 被拉上一行）鎖住（合成資料：Word 固定 0.958 → 0.879）。"""
    cfg, st, doc, spec, el, layout, _job = _screenshot(tmp_path_factory, 144.0)
    styled = s5_settings.run(doc, [spec], [el], layout, cfg, [])
    files = [s6_export.run(styled, OutputFormat.DOCX_FIXED, "s144", cfg, st)]
    rep = s7_verify.run(doc, [spec], [el], layout, styled, files, cfg, st)
    fr = next(f for f in rep.format_reports if f.format == OutputFormat.DOCX_FIXED)
    bad = [i.message for p in fr.pages for i in p.issues if i.code in ("line_rewrapped", "line_extra")]
    assert not bad, bad[:2]


def test_user_correction_path_gives_the_same_score(base, tmp_path):
    """真正的使用者修正單（②重跑）：頁寬記成使用者填的值，可編輯 PDF 的分數和上面直接改頁寬的一樣。"""
    cfg, _st, _doc, spec, _el, _layout, job = base
    k = 1.41
    work = tmp_path / "job"
    shutil.copytree(job, work)
    pipe = Pipeline(work, cfg)
    pipe.state["intent"] = Intent(outputs=[OutputFormat.PDF]).model_dump(mode="json")
    w, h = spec.page_width_pt.value * k, spec.page_width_pt.value * spec.aspect_ratio * k
    pipe.add_corrections([user_correction(2, "size", {"width": w, "height": h, "unit": "pt"})])
    pipe.run()
    sp = pipe.store.load("s2/page-001", PageSpec)
    assert sp.page_width_pt.source == Provenance.USER and sp.page_width_pt.value == pytest.approx(w, rel=1e-3)
    rep = pipe.store.load("s7/fidelity_report", FidelityReport)
    direct = _scores(base, OutputFormat.PDF)[k]
    assert abs(rep.format_scores["pdf"] - direct) <= MAX_SPREAD, (rep.format_scores["pdf"], direct)


def test_no_resize_keeps_the_render_density(base):
    """沒改尺寸：⑦的渲染解析度就是 render_dpi，與修改前完全相同（不把影像一律當 96 dpi 換一把尺）。"""
    cfg, _st, _doc, spec, *_ = base
    assert spec.page_width_pt.source != Provenance.USER
    dpi = float(cfg.section("verify").get("render_dpi", 100))
    page = type("P", (), {"width_pt": spec.page_width_pt.value, "height_pt": spec.page_width_pt.value * spec.aspect_ratio, "placement": None})()
    assert s7_verify.verify_dpi(dpi, page, spec, cfg) == dpi


@pytest.fixture(scope="module")
def notes_native(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("notes")
    cfg = Config.load()
    pipe = Pipeline(tmp / "job", cfg)
    src = FIXTURES / "two_column_notes.pdf"
    pipe.start(src, src.name, Intent(outputs=[OutputFormat.DOCX_FLOW, OutputFormat.DOCX_FIXED]))
    return pipe.run()


@NEEDS_LO
@pytest.mark.parametrize("fmt,floor", [(OutputFormat.DOCX_FLOW, 0.92), (OutputFormat.DOCX_FIXED, 0.92)], ids=["docx_flow", "docx_fixed"])
def test_native_pdf_at_original_size_keeps_the_source_breaks(notes_native, fmt, floor):
    rep: FidelityReport = notes_native
    fr = next(f for f in rep.format_reports if f.format == fmt)
    rewrapped = [i.message for p in fr.pages for i in p.issues if i.code == "line_rewrapped"]
    assert not rewrapped, rewrapped[:3]
    assert rep.format_scores[fmt.value] >= floor, rep.format_scores
