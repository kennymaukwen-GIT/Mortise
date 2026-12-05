"""照片的頁面尺寸推斷（②s2.size 的照片路線）：合成照片（針孔相機：已知焦距、主點在畫面中央；不放任何真實照片）。

對應 stages/s2_page.py 的 _photo_aspect、_photo_size、_reaspect 與 recognition/page_size.decide：
  - 長寬比落在標準規格容許範圍內就吸附（A4 → 210 × 297 mm，容許 ±1 mm），工作影像也重新攤平成標準長寬比；
  - 量不出絕對大小時文件用最常見的尺寸（A4、Letter），標成「推斷、可以改」並附信心值；
  - 非標準尺寸（200 × 200 方形卡片、名片）不硬吸附；
  - 使用者填的尺寸一定照用；
  - 原生 PDF 與截圖的尺寸結果不變。
只跑①②，不跑辨識；UVDoc 權重一律不下載（MORTISE_OFFLINE=1、dewarp_uvdoc="off"）。
"""

from __future__ import annotations

import copy
import math
import tomllib
from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image

from mortise.artifacts import Correction, InputType, Intent, PhysicalSize
from mortise.config import Config
from mortise.pipeline.store import Store
from mortise.recognition import page_geometry as pg
from mortise.recognition import page_size as ps
from mortise.stages import s1_input, s2_page

FIX = Path(__file__).resolve().parents[1] / "fixtures"
MM = 72 / 25.4
CFG_TOML = Path(__file__).resolve().parents[2] / "mortise" / "config" / "default.toml"
SIZES = {k: tuple(v) for k, v in tomllib.loads(CFG_TOML.read_text(encoding="utf-8"))["page_sizes"].items()}


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    monkeypatch.setenv("MORTISE_OFFLINE", "1")


def _cfg(**page) -> Config:
    cfg = Config.load()
    data = copy.deepcopy(cfg.data)
    data["page"].update({"dewarp_uvdoc": "off", **page})
    return Config(data)


# ---------------------------------------------------------------- 合成：已知實際尺寸的頁面 → 針孔相機照片


def _page(w_mm: float, h_mm: float, long_px: int = 1100, seed: int = 0) -> np.ndarray:
    """白紙上一行一行的深色「字」（長短不一的橫條，像文件的內文），四周留白。"""
    rng = np.random.default_rng(seed)
    s = long_px / max(w_mm, h_mm)
    W, H = int(round(w_mm * s)), int(round(h_mm * s))
    img = np.full((H, W, 3), 250, np.uint8)
    m = int(0.09 * min(W, H))
    lh = max(3, int(round(3.7 * s)))  # 約 10.5 pt 的字高
    pitch = int(round(1.6 * lh))
    y = m
    cv2.rectangle(img, (m, y), (m + int(0.5 * (W - 2 * m)), y + 2 * lh), (30, 30, 30), -1)
    y += 4 * lh
    while y < H - m - lh:
        if rng.random() < 0.1:
            y += pitch
            continue
        x = m
        x_end = m + int(rng.uniform(0.55, 1.0) * (W - 2 * m))
        while x < x_end:
            ww = int(rng.integers(2, 7) * lh * 0.9)
            cv2.rectangle(img, (x, y), (min(x + ww, x_end), y + lh), (35, 35, 35), -1)
            x += ww + int(0.6 * lh)
        y += pitch
    return img


def _camera(W: float, H: float, f35: float, tilt_deg: float, az_deg: float, img_long: int = 1300):
    """針孔相機看著頁面中心附近（主點在畫面正中央）。回傳（3×4 投影的 R、C、焦距像素、影像寬高）。"""
    portrait = H >= W
    iw, ih = (int(img_long * 3 / 4), img_long) if portrait else (img_long, int(img_long * 3 / 4))
    f = f35 / 43.27 * math.hypot(iw, ih)
    th, ph = math.radians(tilt_deg), math.radians(az_deg)
    fwd = np.array([math.sin(th) * math.cos(ph), math.sin(th) * math.sin(ph), math.cos(th)])
    z = fwd / np.linalg.norm(fwd)
    x = np.cross([0.0, 1.0, 0.0], z)
    x /= np.linalg.norm(x)
    R = np.stack([x, np.cross(z, x), z])
    tgt = np.array([W / 2, H / 2, 0.0])
    d = f * max(W / (0.72 * iw), H / (0.72 * ih))
    corners = np.array([[0, 0, 0], [W, 0, 0], [W, H, 0], [0, H, 0]], float)
    for _ in range(60):
        C = tgt - d * fwd
        uv = _project(corners, R, C, f, iw, ih)
        if uv[:, 0].min() > 0.04 * iw and uv[:, 0].max() < 0.96 * iw and uv[:, 1].min() > 0.04 * ih and uv[:, 1].max() < 0.96 * ih:
            break
        d *= 1.05
    return R, C, f, iw, ih


def _project(P, R, C, f, iw, ih):
    Pc = (np.asarray(P, float) - C) @ R.T
    return np.stack([f * Pc[:, 0] / Pc[:, 2] + iw / 2, f * Pc[:, 1] / Pc[:, 2] + ih / 2], 1)


def _photo(w_mm: float, h_mm: float, seed: int, f35: float = 26.0, tilt: float = 22.0, az: float = 60.0):
    """頁面 → 照片（桌面背景、輕微光照漸層、模糊、雜訊）。回傳（照片、真的四角）。"""
    page = _page(w_mm, h_mm, seed=seed)
    H, W = page.shape[:2]
    R, C, f, iw, ih = _camera(W, H, f35, tilt, az)
    uv = _project(np.array([[0, 0, 0], [W, 0, 0], [W, H, 0], [0, H, 0]], float), R, C, f, iw, ih)
    src = np.array([[0, 0], [W, 0], [W, H], [0, H]], np.float32)
    M = cv2.getPerspectiveTransform(src - 0.5, uv.astype(np.float32) - 0.5)
    warped = cv2.warpPerspective(page.astype(np.float32), M, (iw, ih), flags=cv2.INTER_AREA)
    mask = cv2.warpPerspective(np.ones((H, W), np.float32), M, (iw, ih), flags=cv2.INTER_LINEAR)[..., None]
    rng = np.random.default_rng(seed)
    n = cv2.resize(rng.standard_normal((ih // 40, iw // 40)).astype(np.float32), (iw, ih), interpolation=cv2.INTER_CUBIC)
    desk = np.array([92, 78, 66], np.float32)[None, None] + (n * 5)[..., None]
    img = warped * mask + desk * (1 - mask)
    yy = np.linspace(0.92, 1.0, ih, dtype=np.float32)[:, None, None]
    img = cv2.GaussianBlur(img * yy, (0, 0), 0.7) + rng.normal(0, 2.5, img.shape).astype(np.float32)
    return np.clip(img, 0, 255).astype(np.uint8), uv


def _save(img: np.ndarray, path: Path, f35: float | None = None) -> None:
    kw: dict = {"quality": 92}
    if f35:
        ex = Image.Exif()
        ex[271], ex[272] = "TestCam", "T1"
        ex.get_ifd(0x8769)[0xA405] = int(round(f35))
        kw["exif"] = ex.tobytes()
    Image.fromarray(img).save(path, "JPEG", **kw)


def _run(tmp_path: Path, img: np.ndarray, name: str, *, f35_exif: float | None = None, known: PhysicalSize | None = None, corrections=()):
    path = tmp_path / name
    _save(img, path, f35_exif)
    cfg = _cfg()
    store = Store(tmp_path / (Path(name).stem + "-job"))
    doc = s1_input.run(path, name, Intent(known_size=known), cfg, store)
    assert doc.pages[0].input_type.value == InputType.PHOTO
    spec = s2_page.run(doc, 0, cfg, list(corrections), store)
    return doc, spec


def _mm(spec) -> tuple[float, float]:
    return spec.page_width_pt.value / MM, spec.page_height_pt / MM


# ---------------------------------------------------------------- ② 照片的尺寸（端到端，只跑①②）


@pytest.mark.parametrize("w,h,name,seed,tilt,az", [
    (210.0, 297.0, "A4 直", 1, 24.0, 70.0),
    (210.0, 297.0, "A4 直", 2, 14.0, 200.0),
    (215.9, 279.4, "Letter 直", 3, 22.0, 120.0),
    (338.67, 190.5, "16:9 簡報", 4, 20.0, 300.0),
])
def test_standard_photo_snaps_to_standard_mm(tmp_path, w, h, name, seed, tilt, az):
    img, _ = _photo(w, h, seed, tilt=tilt, az=az)
    _, spec = _run(tmp_path, img, f"p{seed}.jpg")
    assert spec.quad_method == "edge_fit", (spec.quad_status, spec.notes)
    assert spec.size_name == name and spec.size_basis == "standard", (spec.size_name, spec.size_basis, spec.measured_aspect_ratio, spec.notes)
    wm, hm = _mm(spec)
    assert abs(wm - w) <= 1.0 and abs(hm - h) <= 1.0, (wm, hm)
    # 工作影像也重新攤平成標準長寬比（輸出的頁面才會剛好是這個尺寸）
    iw, ih = spec.working_image_size
    sw, sh = SIZES[name]
    assert abs(ih / iw / (sh / sw) - 1) < 0.002
    assert abs(spec.aspect_ratio - sh / sw) < 1e-9
    # 量到的長寬比照留（吸附之前），誤差很小（真的相機透視：主點在中央、平的紙）
    assert spec.measured_aspect_ratio is not None and abs(spec.measured_aspect_ratio / (h / w) - 1) < 0.01
    # 推斷的尺寸：標成推斷、附信心值、備註寫明可以改
    assert spec.size_inferred is True and spec.page_width_pt.source.value == "inferred"
    assert 0.3 <= spec.page_width_pt.confidence <= 1.0
    assert any("推斷" in n and "請改" in n for n in spec.notes), spec.notes
    assert spec.size_candidates and spec.size_candidates[0]["verdict"] == "snapped"


def test_square_card_is_not_snapped(tmp_path):
    """200 × 200 mm 的方形卡片：不是任何常見規格，不硬吸附；長寬比照量的。"""
    img, _ = _photo(200.0, 200.0, 5, tilt=20.0, az=30.0)
    _, spec = _run(tmp_path, img, "square.jpg")
    assert spec.size_basis == "measured" and spec.size_name == "", (spec.size_basis, spec.size_name, spec.notes)
    assert abs(spec.aspect_ratio - 1.0) < 0.01
    assert spec.size_inferred is True and spec.page_width_pt.confidence < 0.3
    assert spec.size_candidates[0]["verdict"] == "nonstandard"
    assert any("請輸入實際尺寸" in n for n in spec.notes)


def test_business_card_is_not_snapped_to_16_10(tmp_path):
    """名片 90 × 54 mm（長寬比 0.600，與 16:10 的 0.625 差 4%）：平的紙量得準，不套成 16:10 簡報；
    照片專用的補充規格裡有名片，判成名片（90 × 54 mm）。"""
    img, _ = _photo(90.0, 54.0, 6, tilt=18.0, az=250.0)
    _, spec = _run(tmp_path, img, "card.jpg")
    assert "16:10" not in spec.size_name, (spec.size_name, spec.measured_aspect_ratio, spec.notes)
    assert abs(spec.aspect_ratio - 54 / 90) < 0.01
    if spec.size_basis == "standard":
        wm, hm = _mm(spec)
        assert spec.size_name == "名片 橫" and abs(wm - 90) < 1 and abs(hm - 54) < 1


def test_user_size_always_wins(tmp_path):
    """使用者上傳時填了原始尺寸（Letter）：一定照用，工作影像也攤平成那個長寬比（即使照片看起來像 A4）。"""
    img, _ = _photo(210.0, 297.0, 1, tilt=24.0, az=70.0)
    _, spec = _run(tmp_path, img, "user.jpg", known=PhysicalSize(width=215.9, height=279.4, unit="mm"))
    wm, hm = _mm(spec)
    assert abs(wm - 215.9) < 0.05 and abs(hm - 279.4) < 0.05, (wm, hm)
    assert spec.page_width_pt.source.value == "user" and spec.size_basis == "user" and spec.size_inferred is False
    iw, ih = spec.working_image_size
    assert abs(ih / iw / (279.4 / 215.9) - 1) < 0.002


def test_user_size_correction_wins(tmp_path):
    """修正單改尺寸（size）也一樣照用。"""
    img, _ = _photo(200.0, 200.0, 5, tilt=20.0, az=30.0)
    corr = Correction(id="u-size", target_stage=2, page_index=0, field="size", new_value={"width": 200, "height": 200, "unit": "mm"}, source="user")
    _, spec = _run(tmp_path, img, "user2.jpg", corrections=[corr])
    wm, hm = _mm(spec)
    assert abs(wm - 200) < 0.05 and abs(hm - 200) < 0.3 and spec.size_basis == "user"


def test_exif_focal_is_used(tmp_path):
    """EXIF 有 35mm 等效焦距（沒被裁切）：透視反推用已知焦距，結果一樣是 A4。"""
    img, _ = _photo(210.0, 297.0, 7, f35=26.0, tilt=26.0, az=10.0)
    _, spec = _run(tmp_path, img, "exif.jpg", f35_exif=26.0)
    assert any("EXIF" in n and "焦距" in n for n in spec.notes), spec.notes
    assert spec.size_name == "A4 直"
    assert abs(spec.measured_aspect_ratio / (297 / 210) - 1) < 0.01


def test_photo_without_page_does_not_use_frame_aspect(tmp_path):
    """照片裡找不到紙（整張圖）：照片畫面的 4:3 跟紙無關，不可以判成「4:3 簡報 直」。"""
    rng = np.random.default_rng(9)
    n = cv2.resize(rng.standard_normal((40, 30)).astype(np.float32), (900, 1200), interpolation=cv2.INTER_CUBIC)
    img = np.clip(np.array([120, 110, 100], np.float32)[None, None] + (n * 20)[..., None] + rng.normal(0, 3, (1200, 900, 3)), 0, 255).astype(np.uint8)
    _, spec = _run(tmp_path, img, "nopage.jpg")
    if spec.quad_method == "full_image":
        assert spec.size_name == "" and spec.size_basis == "assumed"
        assert spec.page_width_pt.confidence < 0.2
        assert not any("4:3 簡報" in n for n in spec.notes)


# ---------------------------------------------------------------- 原生 PDF 與截圖：結果不變


def test_native_pdf_size_unchanged(tmp_path):
    cfg = _cfg()
    store = Store(tmp_path / "pdf-job")
    doc = s1_input.run(FIX / "slide_basic.pdf", "slide_basic.pdf", Intent(), cfg, store)
    spec = s2_page.run(doc, 0, cfg, [], store)
    assert spec.page_width_pt.value == pytest.approx(960.0, abs=0.05) and spec.page_height_pt == pytest.approx(540.0, abs=0.05)
    assert spec.page_width_pt.source.value == "exact"
    assert spec.size_basis == "" and spec.size_name == "" and spec.size_inferred is False and spec.measured_aspect_ratio is None


def test_screenshot_size_unchanged(tmp_path):
    """平塗的 16:9 截圖：仍走原本的路線（整張圖就是頁面、16:9 clear → 960 pt 寬），照片欄位留預設值。"""
    img = np.full((720, 1280, 3), 245, np.uint8)
    cv2.rectangle(img, (0, 0), (1280, 60), (40, 70, 130), -1)
    for k in range(8):
        cv2.rectangle(img, (100, 140 + 60 * k), (100 + 90 * (k + 4), 170 + 60 * k), (30, 30, 30), -1)
    path = tmp_path / "shot.png"
    Image.fromarray(img).save(path)
    cfg = _cfg()
    store = Store(tmp_path / "shot-job")
    doc = s1_input.run(path, "shot.png", Intent(), cfg, store)
    assert doc.pages[0].input_type.value == InputType.SCREENSHOT
    spec = s2_page.run(doc, 0, cfg, [], store)
    assert spec.size_candidates and spec.size_candidates[0]["name"] == "16:9 簡報" and spec.size_candidates[0]["verdict"] == "clear"
    assert spec.page_width_pt.value == pytest.approx(960.0)
    assert spec.size_basis == "" and spec.measured_aspect_ratio is None and spec.size_inferred is False
    assert spec.working_image_size == (1280, 720)


# ---------------------------------------------------------------- page_size.decide 與長寬比的單元測試


def _dec(a: float, n: float, w: float, q: float, **hints):
    return ps.decide(a, SIZES, {"aspect_error": n * a, "aspect_error_wide": w * a, "wide_weight": q, **hints})


@pytest.mark.parametrize("a,name", [(297 / 210, "A4 直"), (279.4 / 215.9, "Letter 直"), (540 / 960, "16:9 簡報"), (210 / 297, "A4 橫"), (0.75, "4:3 簡報")])
def test_decide_snaps_exact_aspects(a, name):
    d = _dec(a * 1.003, 0.005, 0.03, 0.08)
    assert d["snapped"] and d["name"] == name
    w, h = SIZES.get(name, (None, None)) if name in SIZES else (None, None)
    if w:
        assert d["width_pt"] == pytest.approx(w) and d["height_pt"] == pytest.approx(h)
    assert d["aspect"] == pytest.approx(d["height_pt"] / d["width_pt"])


def test_decide_no_scale_cue_prefers_a4_over_a3_a5():
    """沒有絕對尺度線索：ISO A 家族裡選文件最常見的 A4（以前是依名稱排序，A3 排第一）。"""
    d = _dec(297 / 210, 0.005, 0.03, 0.08)
    assert d["name"] == "A4 直" and not d["scale_observable"]
    assert 0.5 < d["confidence"] < 0.95  # 家族很確定，但大小是先驗：信心值不到確定
    assert "最常見" in d["reason"]


@pytest.mark.parametrize("a", [1.0, 0.6, 1.5, 0.45])
def test_decide_nonstandard_not_snapped(a):
    d = _dec(a, 0.005, 0.03, 0.08)
    assert not d["snapped"] and d["name"] == "" and d["aspect"] == pytest.approx(a)
    assert d["confidence"] < 0.3


def test_decide_curved_paper_snaps_within_wide_error():
    """紙彎曲（誤差大）：量到 1.444（比 A4 多 2%）仍判成 A4；4:3 直式（簡報轉直的）在照片裡很少見，不會勝出。"""
    d = _dec(1.444, 0.03, 0.12, 0.35)
    assert d["snapped"] and d["name"] == "A4 直"
    d2 = _dec(1.333, 0.03, 0.12, 0.35)
    assert d2["name"] != "4:3 簡報 直"


def test_decide_respects_hard_cap():
    """與最近的標準規格差超過 snap_max_rel（10%）就不吸附，不論誤差多大（1.15 與 Letter 直 的 1.294 差 11.8%）。"""
    d = _dec(1.15, 0.05, 0.3, 0.5)
    assert not d["snapped"] and d["verdict"] in ("near", "nonstandard")


def test_infer_size_default_mode_unchanged():
    """預設（prior_mode="family"）的行為不變：沒有尺度線索時同家族信心值相同。"""
    cands = ps.infer_size(297 / 210, SIZES)
    iso = [c.confidence for c in cands if c.family == cands[0].family]
    assert max(iso) - min(iso) < 0.05


def test_focal_from_35mm():
    f = pg.focal_from_35mm(26, (4032, 3024))
    assert f == pytest.approx(26 / 43.27 * 5040.0, rel=1e-6)
    assert pg.focal_from_35mm(26, (2016, 1512)) == pytest.approx(f / 2, rel=1e-6)  # 縮放過的照片照樣成立
    assert pg.focal_from_35mm(0, (100, 100)) is None and pg.focal_from_35mm(None, (100, 100)) is None


def test_aspect_uncertainty_principal_point():
    """主點偏移的敏感度：正面拍很小，斜拍大；已知焦距時焦距項為 0。"""
    W, H = 840.0, 1188.0
    out = {}
    for tilt in (3.0, 28.0):
        R, C, f, iw, ih = _camera(W, H, 26.0, tilt, 45.0)
        c = _project(np.array([[0, 0, 0], [W, 0, 0], [W, H, 0], [0, H, 0]], float), R, C, f, iw, ih)
        u = pg.aspect_uncertainty(c, (iw, ih))
        uk = pg.aspect_uncertainty(c, (iw, ih), focal_px=f)
        assert u["value"] == pytest.approx(H / W, rel=0.005)
        assert uk["focal"] == 0.0
        out[tilt] = u["pp"]
    assert out[3.0] < out[28.0] and out[28.0] < 0.06


def test_measure_line_pitch_on_synthetic_page():
    """行距量測（弱的絕對尺度線索）：合成頁面的行距已知。"""
    page = _page(210.0, 297.0, long_px=1400, seed=3)
    s = 1400 / 297.0
    lh = max(3, int(round(3.7 * s)))
    true_pitch = int(round(1.6 * lh))
    lp = ps.measure_line_pitch(page)
    assert lp and abs(float(np.median(lp)) / true_pitch - 1) < 0.03
    assert ps.measure_line_pitch(np.full((300, 200, 3), 255, np.uint8)) == []


def test_reaspect_rescales_dewarp_maps():
    """彎曲攤平的結果改成標準長寬比：寬度不變、高度縮放，逐像素對應圖一起縮放（存檔的對應圖才對得上工作影像）。"""
    from mortise.recognition.dewarp import DewarpResult

    rng = np.random.default_rng(0)
    src = rng.integers(0, 255, (300, 400, 3)).astype(np.uint8)
    Ho, Wo = 140, 100
    # 對應圖：工作影像像素中心 → 原照片（連續座標）；這裡是平移 + 縮放
    xs, ys = np.meshgrid(np.arange(Wo) + 0.5, np.arange(Ho) + 0.5)
    mx, my = (50 + 2.0 * xs).astype(np.float32), (10 + 2.0 * ys).astype(np.float32)
    flat = cv2.remap(src, mx - 0.5, my - 0.5, cv2.INTER_LINEAR)
    H = np.diag([0.5, 0.5, 1.0])
    dres = DewarpResult(image=flat, map_x=mx, map_y=my, applied=True, source="measured", curved=True, homography=H.copy())
    new, H2 = s2_page._reaspect(src, None, flat, H, dres, True, 1.5, {})
    assert new.shape[:2] == (150, 100) and dres.map_x.shape == (150, 100) and dres.image is new
    assert H2[1, 1] == pytest.approx(0.5 * 150 / 140) and H2[0, 0] == pytest.approx(0.5)
    # 縮放後的對應圖仍是同一個映射（頁面上同一個相對位置 → 原照片同一點）
    assert float(dres.map_y[75, 0]) == pytest.approx(10 + 2.0 * (75.5 * 140 / 150), abs=0.01)
    assert float(dres.map_x[0, -1]) == pytest.approx(50 + 2.0 * 99.5, abs=1e-3)


# ---------------------------------------------------------------- 審查後補的情況（整張圖就是頁面、差 1～2% 的非標準紙、分票、四角不可靠、使用者尺寸、裁切過的 EXIF）


def _scan_like(w_mm: float, h_mm: float, seed: int) -> np.ndarray:
    """掃描 App 裁好的頁面（沒有桌面背景、整張圖就是紙）：頁面本身、一點亮度縮放與雜訊。"""
    page = _page(w_mm, h_mm, long_px=1400, seed=seed).astype(np.float32)
    rng = np.random.default_rng(seed)
    return np.clip(page * 0.96 + rng.normal(0, 3.0, page.shape), 0, 255).astype(np.uint8)


def test_whole_page_scan_uses_image_aspect(tmp_path):
    """整張圖就是頁面（四周是均勻的頁邊色）：長寬比就是紙的。Letter 的掃描影像判成 Letter（以前被當成找不到紙、假設 A4 長邊）。"""
    img = _scan_like(215.9, 279.4, 11)
    _, spec = _run(tmp_path, img, "scanapp.jpg")
    assert spec.quad_method == "full_image" and spec.quad_status == "ok", (spec.quad_status, spec.notes)
    assert spec.size_name == "Letter 直" and spec.size_basis == "standard", (spec.size_name, spec.size_basis, spec.notes)
    wm, hm = _mm(spec)
    assert abs(wm - 215.9) <= 1.0 and abs(hm - 279.4) <= 1.0
    assert spec.page_width_pt.confidence >= 0.6
    assert spec.measured_aspect_ratio == pytest.approx(img.shape[0] / img.shape[1], rel=1e-4)
    assert not any("找不到" in n for n in spec.notes), spec.notes  # 不再同時說「整張圖就是頁面」和「找不到紙的邊緣」


def test_whole_page_scan_user_size_uses_both_sides(tmp_path):
    """整張圖就是頁面、使用者填了尺寸：寬高都照用，整張圖重新取樣成那個長寬比（以前只用寬度）。"""
    img = _scan_like(215.9, 279.4, 12)
    _, spec = _run(tmp_path, img, "scanapp2.jpg", known=PhysicalSize(width=210, height=297, unit="mm"))
    assert spec.quad_method == "full_image"
    wm, hm = _mm(spec)
    assert abs(wm - 210) < 0.05 and abs(hm - 297) < 0.05, (wm, hm)
    iw, ih = spec.working_image_size
    assert abs(ih / iw / (297 / 210) - 1) < 0.002
    assert any("長寬比" in n and "提醒" in n for n in spec.notes), spec.notes  # Letter 的紙填 A4：差 9%，照用但提醒


def _fake_quad(notes=(), status="not_found"):
    from types import SimpleNamespace

    return SimpleNamespace(notes=list(notes), status=status, method="full_image")


def _lit(h: int, w: int, seed: int, uniform: bool) -> np.ndarray:
    rng = np.random.default_rng(seed)
    img = np.full((h, w, 3), 240.0, np.float32)
    for k in range(10):
        y = int(h * (0.1 + 0.08 * k))
        img[y:y + max(3, h // 80), int(0.1 * w):int(0.8 * w)] = 40
    if not uniform:  # 拍照的明暗變化（暗角、漸層）
        yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
        img *= (0.7 + 0.3 * (xx / w))[..., None] * (1 - 0.25 * (((xx - w / 2) / w) ** 2 + ((yy - h / 2) / h) ** 2))[..., None]
    return np.clip(img + rng.normal(0, 2.0, img.shape), 0, 255).astype(np.uint8)


def test_not_found_frame_vs_maybe_page():
    """找不到紙：整張圖是相機比例（4:3）而且有拍照的明暗變化 → 不猜規格；整張圖剛好是 A4 比例（不是相機比例）→ 可能是掃描 App 裁好的，
    先用 A4、信心值最多 size_maybe_page_conf；16:9 但光照完全均勻 → 不是拍的，也當成可能的頁面。"""
    c = dict(_cfg().section("page"))
    for (h, w, uniform), want in [((1200, 900, False), "assumed"), ((1414, 1000, False), "A4 直"), ((720, 1280, True), "16:9 簡報")]:
        geo: dict = {}
        img = _lit(h, w, 3, uniform)
        out, matrix, aspect = s2_page._whole_image_size(img, _fake_quad(), False, False, SIZES, None, c, "image/jpeg", geo)
        d = geo["_size"]
        if want == "assumed":
            assert d["basis"] == "assumed" and d["name"] == "" and d["confidence"] < 0.1
            assert aspect == pytest.approx(h / w)
        else:
            assert d["name"] == want and d["verdict"] == "ambiguous", (d["name"], d.get("verdict"))
            assert d["confidence"] <= float(c["size_maybe_page_conf"]) + 1e-9
            assert all(x["confidence"] <= float(c["size_maybe_page_conf"]) + 1e-9 for x in s2_page._photo_candidates(d))
            assert aspect == pytest.approx(d["height_pt"] / d["width_pt"])
            assert out.shape[1] == w and abs(out.shape[0] / w - aspect) < 1.0 / w + 1e-9
    # 相機原檔（EXIF 有廠牌型號、沒裁切）就算整張圖是頁面的樣子也不猜
    geo = {}
    s2_page._whole_image_size(_lit(1414, 1000, 4, False), _fake_quad(), False, True, SIZES, None, c, "image/jpeg", geo)
    assert geo["_size"]["basis"] == "assumed"


@pytest.mark.parametrize("w,h,seed,tilt,az", [(195.0, 270.0, 21, 20.0, 40.0), (127.0, 177.8, 22, 18.0, 160.0)])
def test_near_standard_paper_not_forced_to_a4(tmp_path, w, h, seed, tilt, az):
    """和 A4 只差 1～2% 的紙（16 開 195 × 270、5×7 吋相片 127 × 177.8）：平的紙量得準，不硬套成 A4、不把內容拉伸成 A4 的長寬比。
    照片專用的補充規格有它們，所以判成它們自己（5×7 和 A4 只差 1%，在量測誤差內分不出：ambiguous，信心值低，請使用者確認）。"""
    img, _ = _photo(w, h, seed, tilt=tilt, az=az)
    _, spec = _run(tmp_path, img, f"near{seed}.jpg")
    assert spec.size_name != "A4 直", (spec.size_name, spec.measured_aspect_ratio, spec.notes)
    assert abs(spec.aspect_ratio / (h / w) - 1) < 0.006
    if spec.size_basis == "standard":
        wm, hm = _mm(spec)
        assert abs(wm - w) <= 1.0 and abs(hm - h) <= 1.0, (spec.size_name, wm, hm)


def test_decide_near_standard_without_extra_sizes_is_not_snapped():
    """規格表沒有 16 開時：量到 1.385（與 A4 差 2.1%，超出平的紙的量測誤差 ±1.5%）→ near：不吸附、長寬比照量的，提示最接近 A4。"""
    d = _dec(270 / 195, 0.005, 0.03, 0.05)
    assert d["verdict"] == "near" and not d["snapped"] and d["near"] == "A4 直"
    assert d["aspect"] == pytest.approx(270 / 195) and d["confidence"] < 0.3
    assert "最接近「A4 直」" in d["reason"] and "超出量測誤差" in d["reason"]
    # 只差 1.0%（5×7 吋）時在誤差內，沒有補充規格就照樣吸附成 A4；有補充規格時分不出來（ambiguous），先用長寬比最接近的
    table, pri = s2_page._photo_sizes(SIZES, _cfg().section("page"))
    d2 = ps.decide(177.8 / 127, table, {"aspect_error": 0.007, "aspect_error_wide": 0.042, "wide_weight": 0.05}, {"size_priors": pri})
    assert d2["verdict"] == "ambiguous" and d2["name"] == "5×7 吋相片 直" and d2["confidence"] < 0.6
    assert any(c.name == "A4 直" for c in d2["candidates"])


def test_decide_split_between_families_uses_closest_standard():
    """兩個標準家族分票（都不到 0.6）：不當成非標準。4:3 投影片量得準但誤差估得大（3%）→ 先用 4:3（254 × 190.5 mm），信心值低；
    彎 2% 的 Letter（量到 1.312，誤差 6%）→ 先用 Letter，不是 A4。"""
    d = _dec(0.7502, 0.0308, 0.0441, 0.05)
    assert d["verdict"] == "ambiguous" and d["name"] == "4:3 簡報" and d["confidence"] < 0.6
    assert d["width_pt"] == pytest.approx(720.0) and d["height_pt"] == pytest.approx(540.0)
    d2 = _dec(1.3117, 0.058, 0.12, 0.35)
    assert d2["verdict"] == "ambiguous" and d2["name"] == "Letter 直"
    # 不符合任何規格時，「最接近」依長寬比的對數差算（1.15 最接近 Letter 直，不是信心值最高的家族）
    d3 = _dec(1.15, 0.005, 0.03, 0.05)
    assert d3["verdict"] == "nonstandard" and "最接近的「Letter 直」" in d3["reason"]


def _dec_photo(a: float, n: float, w: float, q: float, **hints):
    """照片用的規格表（含台灣常用的補充規格）跑 decide。"""
    table, pri = s2_page._photo_sizes(SIZES, _cfg().section("page"))
    return ps.decide(a, table, {"aspect_error": n * a, "aspect_error_wide": w * a, "wide_weight": q, **hints}, {"size_priors": pri})


def test_decide_clearly_closer_standard_wins_over_prior():
    """長寬比明顯更接近另一個規格（近了窄的誤差以上）時，不因先驗比較高就套用 A4。
    16 開紙、沒有 EXIF（誤差估 1.46%）：A4 的後驗較高（約 0.43）但差 2.1%，16 開只差 0.05% → 先用 16 開、請確認，不吸附成 A4。"""
    d = _dec_photo(1.3853, 0.0146, 0.0346, 0.05)
    assert d["verdict"] == "ambiguous" and d["name"] == "16 開 直"
    assert d["aspect"] == pytest.approx(270 / 195, rel=1e-3) and d["confidence"] < 0.6
    assert any(c.name == "A4 直" for c in d["candidates"])
    # 量得準的 A4（只差 0.3%）不受影響
    d2 = _dec_photo(297 / 210 * 1.003, 0.005, 0.03, 0.02)
    assert d2["verdict"] == "snapped" and d2["name"] == "A4 直"


def test_decide_scale_reference_prefers_plausible_standard():
    """不吸附（near）或分不出來時，大小參考「可能的規格」裡長寬比最接近的，不是單純長寬比最接近、卻幾乎不可能的那個；
    四角不可靠時量到的長寬比本身不可信，大小參考最可能的規格。
    - 彎的 Legal 紙（量到 1.680，誤差估 6.8%）：名片（差 0.8%、信心值很低）不當參考 → 用 Legal（長邊 355.6 mm）
    - 量到 0.604、誤差估 6.3%：16:9 簡報信心值較高但差 7%，名片只差 0.7%。
      四角可靠 → 先用名片（請確認）；四角不可靠（例如框到投影片裡的內容區塊）→ 長寬比照量的，大小參考 16:9 簡報"""
    mm = 72 / 25.4
    d = _dec_photo(1.680, 0.0684, 0.12, 0.35)
    assert (d["name"] or d.get("near")) == "Legal 直", (d["verdict"], d["name"], d.get("near"))
    assert max(d["width_pt"], d["height_pt"]) / mm == pytest.approx(355.6, abs=0.5)
    d1 = _dec_photo(0.604, 0.0625, 0.0643, 0.02)
    assert d1["verdict"] == "ambiguous" and d1["name"] == "名片 橫" and d1["confidence"] < 0.6
    d2 = _dec_photo(0.604, 0.0625, 0.0643, 0.02, allow_snap=False, unsure_reason="測試")
    assert d2["verdict"] == "near" and d2["near"] == "16:9 簡報" and not d2["snapped"]
    assert d2["aspect"] == pytest.approx(0.604) and max(d2["width_pt"], d2["height_pt"]) / mm == pytest.approx(338.67, abs=0.5)
    assert "四角可能不準" in d2["reason"] and d2["confidence"] < 0.3
    # 兩個規格的長寬比差距小於量測誤差（91 × 55 mm 卡片：Legal 橫差 0.45%、名片差 0.73%）→ 取信心值高的名片，不是 Legal
    d3 = _dec_photo(0.6043, 0.0138, 0.0305, 0.02, allow_snap=False, unsure_reason="測試")
    assert d3["verdict"] == "near" and d3["near"] == "名片 橫"
    assert max(d3["width_pt"], d3["height_pt"]) / mm == pytest.approx(90.0, abs=0.5)


def test_unreliable_corners_do_not_snap():
    """四角不可靠（照片裡不只一張紙、紙超出畫面、四角信心值低）：decide 不吸附（near），工作影像不重新攤平。"""
    d = ps.decide(0.6104, SIZES, {"aspect_error": 0.006, "aspect_error_wide": 0.014, "wide_weight": 0.15, "allow_snap": False,
                                  "unsure_reason": "照片裡不只一張紙"})
    assert not d["snapped"] and d["verdict"] == "near" and d["aspect"] == pytest.approx(0.6104)
    assert d["confidence"] < 0.3 and "四角可能不準" in d["reason"]
    from types import SimpleNamespace

    from mortise.recognition.types import Estimate

    c = dict(_cfg().section("page"))
    corners = np.array([[100.0, 100.0], [900.0, 120.0], [880.0, 700.0], [110.0, 690.0]])
    for status, conf, want in [("multiple_pages", 0.37, False), ("cut_off", 0.8, False), ("low_contrast", 0.3, False), ("ok", 0.45, False),
                               ("ok", 0.9, True), ("curved_edge", 0.05, True)]:
        q = SimpleNamespace(aspect=Estimate(0.72, 0.002, 0.9), aspect_method="perspective", status=status, method="edge_fit", corners=corners,
                            corner_error_px=np.full(4, 0.5), confidence=conf, notes=[])
        info = s2_page._photo_aspect(q, "edge_fit", 0.72, None, False, (1000, 800), None, False, c, "image/jpeg")
        assert info["allow_snap"] is want, (status, conf, info)
        if not want:
            assert info["unsure_reason"]
    qu = SimpleNamespace(aspect=None, aspect_method="", status="user", method="user", corners=corners, corner_error_px=np.zeros(4), confidence=1.0, notes=[])
    assert s2_page._photo_aspect(qu, "user", 0.72, None, False, (1000, 800), None, False, c, "image/jpeg")["allow_snap"] is True


def test_user_landscape_size_on_portrait_paper_note(tmp_path):
    """使用者填橫式 297 × 210、照片裡的紙是直的：寬高對調成 210 × 297，說明文字的方向要寫對；長寬比差很多（填 100 × 100）時照用但提醒。"""
    img, _ = _photo(210.0, 297.0, 1, tilt=24.0, az=70.0)
    _, spec = _run(tmp_path, img, "swap.jpg", known=PhysicalSize(width=297, height=210, unit="mm"))
    wm, hm = _mm(spec)
    assert abs(wm - 210) < 0.05 and abs(hm - 297) < 0.05
    note = next(n for n in spec.notes if "對調" in n)
    assert "你填的是橫式 297 × 210 mm" in note and "紙是直的" in note, note
    _, spec2 = _run(tmp_path, img, "square_user.jpg", known=PhysicalSize(width=100, height=100, unit="mm"))
    wm2, hm2 = _mm(spec2)
    assert abs(wm2 - 100) < 0.05 and abs(hm2 - 100) < 0.05
    assert any("提醒" in n and "1.000" in n and "1.41" in n for n in spec2.notes), spec2.notes
    _, spec3 = _run(tmp_path, img, "a4_user.jpg", known=PhysicalSize(width=210, height=297, unit="mm"))
    assert not any("提醒" in n for n in spec3.notes)  # 長寬比相符就不提醒


def test_cropped_photo_with_rewritten_exif_does_not_use_focal(tmp_path):
    """編修軟體裁切後把 EXIF 的原始寬高也改成裁切後的大小：寬高比對不出來，但影像已不是相機原始比例（4:3 等），不用 EXIF 焦距。"""
    img, _ = _photo(210.0, 297.0, 7, f35=26.0, tilt=26.0, az=10.0)
    crop = img[40:, 25:]  # 只裁左上，紙仍在畫面內
    path = tmp_path / "crop.jpg"
    ex = Image.Exif()
    ex[271], ex[272] = "TestCam", "T1"
    sub = ex.get_ifd(0x8769)
    sub[0xA405], sub[0xA002], sub[0xA003] = 26, crop.shape[1], crop.shape[0]
    Image.fromarray(crop).save(path, "JPEG", quality=92, exif=ex.tobytes())
    cfg = _cfg()
    store = Store(tmp_path / "crop-job")
    doc = s1_input.run(path, "crop.jpg", Intent(), cfg, store)
    spec = s2_page.run(doc, 0, cfg, [], store)
    assert any("裁切過" in n for n in spec.notes), spec.notes
    assert not any("依 EXIF 的焦距" in n for n in spec.notes)
    # 原始照片（相機比例、寬高相符）照樣採用
    im = Image.open(path)
    fpx, camera, note, original = s2_page._exif_focal(im, crop.shape[1::-1], cfg.section("page"))
    assert fpx is None and camera and not original
