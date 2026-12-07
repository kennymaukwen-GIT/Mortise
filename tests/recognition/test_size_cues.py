"""照片紙張大小的尺度線索（recognition/scale_cues.py）與「長寬比相同的尺寸一律請使用者確認」（page_size.decide、②）。

全部用合成資料：PIL 以已知字級把虛構的拉丁字母／漢字排在已知大小的紙上，再用針孔相機（已知焦距）拍成照片；
EXIF 對焦距離是合成的 SubjectDistance 與合成的 Apple MakerNote 位元組（沒有真機照片）。只跑①②，不跑辨識；
UVDoc 權重不下載（MORTISE_OFFLINE=1、dewarp_uvdoc="off"）。
"""

from __future__ import annotations

import copy
import math
import random
import struct
import sys
import tomllib
from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFont

from mortise.artifacts import Correction, InputType, Intent, PhysicalSize
from mortise.config import Config
from mortise.pipeline.store import Store
from mortise.recognition import page_size as ps
from mortise.recognition import scale_cues as sc
from mortise.stages import s1_input, s2_page
from mortise.tools import fontfind

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_page_size_photo import _camera, _project  # noqa: E402

FIX = Path(__file__).resolve().parents[1] / "fixtures"
MM = 72 / 25.4
CFG_TOML = Path(__file__).resolve().parents[2] / "mortise" / "config" / "default.toml"
SIZES = {k: tuple(v) for k, v in tomllib.loads(CFG_TOML.read_text(encoding="utf-8"))["page_sizes"].items()}
ISO_A = ("A3 直", "A4 直", "A5 直", "A6 直", "B5 直（JIS）", "B4 直（JIS）")
# 照片用的規格表與先驗（②同樣的做法：[page_sizes] 加上 size_photo_extra 的 A6、B5、B4……）
TABLE, PRIORS = s2_page._photo_sizes(SIZES, Config.load().section("page"))


def _decide(a: float, hints: dict) -> dict:
    return ps.decide(a, TABLE, hints, {"auto_accept": 0.6, "size_priors": PRIORS})


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    monkeypatch.setenv("MORTISE_OFFLINE", "1")


def _cfg(**page) -> Config:
    cfg = Config.load()
    data = copy.deepcopy(cfg.data)
    data["page"].update({"dewarp_uvdoc": "off", **page})
    return Config(data)


def _font(family: str):
    r = fontfind.find_file(family)
    if r is None:
        pytest.skip(f"這台機器沒有字型 {family}")
    return r


WORDS = ("lorem ipsum dolor sit amet consectetur adipiscing elit sed do eiusmod tempor incididunt ut labore et dolore magna aliqua "
         "enim ad minim veniam quis nostrud exercitation ullamco laboris nisi aliquip ex ea commodo consequat").split()
HANZI = "的一是在不了有和人這中大為上個國我以要他時來用們生到作地於出就分對成會可主發年動同工也能下過子說產種面而方後多定行學法所民得經十三之進著等部度家電力裡如水化高自二理起小物現實加量都兩體制機當使點從業本去把性好應開它合還因由其些然前外天政四日那社義事平形相全表間樣與關各重新線內數正心反你明看原又麼利比或但質氣第向道命此變條只沒結解問意建月公無系軍很情者最立代想已通並提直題黨程展五果料象員革位入常文總次品式活設及管特件長求老頭基資邊流路級少圖山統接知較將組見計別她手角期根論運農指幾九區強放決西被幹做必戰先回則任取據處隊南給色光門即保治北造百規熱領七海口東導器壓志世金增爭濟階油思術極交受聯什認六共權收證改清己美再採轉更單風切打白教速花帶安場身車例真務具萬每目至達走積示議聲報鬥完類八離華名確才科張信馬節話米整空元況今集溫傳土許步群廣石記需段研界拉林律叫且究觀越織裝影算低持音眾書布復容兒須際商非驗連斷深難近礦千週委素技備半辦青省列習響約支般史感勞便團往酸歷市克何除消構府稱太準精值號率族維劃選標寫存候毛親快效斯院查江型眼王按格養易置派層片始卻專狀育廠京識適屬圓包火住調滿縣局照參紅細引聽該鐵價嚴"


def _page(w_mm: float, h_mm: float, body_pt: float, *, script: str = "latin", heading_pt: float | None = 16.0, margin_mm: float = 15.0,
          long_px: int = 1800, seed: int = 0, holes: bool = False, blank: bool = False) -> np.ndarray:
    """白紙上用已知字級排的虛構內文（拉丁字母或漢字），左邊界 margin_mm；holes：ISO 838 兩孔（孔距 80 mm、孔徑 6 mm、離邊 12 mm）。"""
    s = long_px / max(w_mm, h_mm)  # 像素／mm
    W, H = int(round(w_mm * s)), int(round(h_mm * s))
    img = Image.new("RGB", (W, H), (248, 247, 244))
    d = ImageDraw.Draw(img)
    rng = random.Random(seed)
    if not blank:
        fam = "WenQuanYi Zen Hei" if script == "cjk" else "Liberation Serif"
        path, idx = _font(fam)
        px = lambda pt: max(4, int(round(pt / MM * s)))  # noqa: E731
        body = ImageFont.truetype(path, px(body_pt), index=idx)
        x0, x1 = int(margin_mm * s), int(W - margin_mm * s)
        y = int(margin_mm * 1.2 * s)
        if heading_pt:
            head = ImageFont.truetype(path, px(heading_pt), index=idx)
            d.text((x0, y), "Lorem ipsum dolor" if script == "latin" else HANZI[40:52], font=head, fill=(20, 20, 20))
            y += int(px(heading_pt) * 2.0)
        pitch = int(px(body_pt) * 1.45)
        while y < H - margin_mm * 1.2 * s - pitch:
            if rng.random() < 0.12:
                y += pitch
                continue
            line, k = "", rng.randrange(1000)
            while True:
                nxt = (line + " " + WORDS[k % len(WORDS)]).strip() if script == "latin" else line + HANZI[k % len(HANZI)]
                if d.textlength(nxt, font=body) > (x1 - x0) * rng.uniform(0.75, 1.0):
                    break
                line, k = nxt, k + rng.randrange(1, 7)
            d.text((x0, y), line, font=body, fill=(25, 25, 25))
            y += pitch
    a = np.asarray(img).copy()
    if holes:
        r = int(round(3.0 * s))
        for yy in (h_mm / 2 - 40, h_mm / 2 + 40):
            cv2.circle(a, (int(round(12 * s)), int(round(yy * s))), r, (90, 80, 70), -1, lineType=cv2.LINE_AA)
    return a


def _photo(page: np.ndarray, seed: int, f35: float = 26.0, tilt: float = 18.0, az: float = 60.0, img_long: int = 2000):
    """頁面 → 針孔相機照片（桌面背景、輕微模糊與雜訊）。回傳（照片、四角、焦距像素、相機中心、頁面像素對 mm 的比例）。"""
    H, W = page.shape[:2]
    R, C, f, iw, ih = _camera(W, H, f35, tilt, az, img_long=img_long)
    uv = _project(np.array([[0, 0, 0], [W, 0, 0], [W, H, 0], [0, H, 0]], float), R, C, f, iw, ih)
    src = np.array([[0, 0], [W, 0], [W, H], [0, H]], np.float32)
    M = cv2.getPerspectiveTransform(src - 0.5, uv.astype(np.float32) - 0.5)
    warped = cv2.warpPerspective(page.astype(np.float32), M, (iw, ih), flags=cv2.INTER_AREA)
    mask = cv2.warpPerspective(np.ones((H, W), np.float32), M, (iw, ih), flags=cv2.INTER_LINEAR)[..., None]
    rng = np.random.default_rng(seed)
    desk = np.array([92, 78, 66], np.float32)[None, None]
    img = warped * mask + desk * (1 - mask)
    img = cv2.GaussianBlur(img, (0, 0), 0.6) + rng.normal(0, 2.0, img.shape).astype(np.float32)
    return np.clip(img, 0, 255).astype(np.uint8), uv, f, C, R


def _save(img: np.ndarray, path: Path, f35: float | None = None, subject_m: float | None = None) -> None:
    ex = Image.Exif()
    ex[271], ex[272] = "TestCam", "T1"
    if f35:
        ex.get_ifd(0x8769)[0xA405] = int(round(f35))
    if subject_m:
        ex.get_ifd(0x8769)[0x9206] = subject_m
    Image.fromarray(img).save(path, "JPEG", quality=92, exif=ex.tobytes())


def _run(tmp_path: Path, img: np.ndarray, name: str, *, f35: float | None = None, subject_m: float | None = None,
         known: PhysicalSize | None = None, corrections=(), **page):
    path = tmp_path / name
    _save(img, path, f35, subject_m)
    cfg = _cfg(**page)
    store = Store(tmp_path / (Path(name).stem + "-job"))
    doc = s1_input.run(path, name, Intent(known_size=known), cfg, store)
    assert doc.pages[0].input_type.value == InputType.PHOTO
    return s2_page.run(doc, 0, cfg, list(corrections), store)


def _mm(spec) -> tuple[float, float]:
    return spec.page_width_pt.value / MM, spec.page_height_pt / MM


def _a_family_hints(cues=None, **kw):
    a = 297 / 210
    return {"aspect_error": 0.006 * a, "aspect_error_wide": 0.03 * a, "wide_weight": 0.08, "scale_cues": cues, **kw}


def _cues_for(paper_w_pt: float, body_pt: float, *, margin_mm: float | None = None, sizes_pt=(), px_w: int = 1400, lines: int = 30):
    """直接造一組量測值：內文字級 body_pt 印在頁寬 paper_w_pt 的紙上，影像寬 px_w 像素。"""
    k = px_w / paper_w_pt  # 像素／pt
    em = body_pt * k
    c = sc.ScaleCues(page_px=(px_w, int(px_w * 1.414)), n_lines=lines, body_em_px=em, body_ink_px=em * 0.9, body_lines=lines,
                     body_core_ratio=0.55, script="latin", params=sc._p(None))
    c.sizes_em_px = [(em, 1.0, lines)] + [(p * k, 0.1, 2) for p in sizes_pt]
    if margin_mm is not None:
        c.margin_frac = (margin_mm * MM / paper_w_pt, margin_mm * MM / paper_w_pt)
    return c


# ---------------------------------------------------------------- 線索的單元測試


def test_paper_key_strips_orientation():
    assert sc.paper_key("A4 直") == "A4"
    assert sc.paper_key("B5 直（JIS）") == "B5（JIS）"
    assert sc.paper_key("Letter 橫") == "Letter"


@pytest.mark.parametrize("script,body_pt", [("latin", 10.0), ("latin", 12.0), ("cjk", 10.5), ("cjk", 14.0)])
def test_text_size_measured_on_flat_page(script, body_pt):
    """平的頁面（沒有透視）：量到的內文字級（em）和排版用的字級相差在 10% 內，文字種類分得出來。"""
    page = _page(148, 210, body_pt, script=script, long_px=1800, seed=3)
    cues = sc.measure(page)
    px_per_pt = page.shape[1] / (148 * MM)
    assert cues.script == script
    assert cues.body_em_px == pytest.approx(body_pt * px_per_pt, rel=0.10)
    assert cues.body_lines >= 8
    assert cues.margin_frac is not None and cues.margin_frac[0] == pytest.approx(15 / 148, abs=0.012)
    assert cues.seconds < 1.0


def test_text_size_likelihood_prefers_the_true_paper():
    """內文 12 pt 的 A5：換算到 A4 是 17 pt、A3 是 24 pt（文件很少見），A5 的似然最高。"""
    c = _cues_for(SIZES["A5 直"][0], 12.0)
    lik = {n: c.parts(*SIZES[n], n, False)["text_size"] for n in ("A3 直", "A4 直", "A5 直")}
    assert lik["A5 直"] > max(lik["A4 直"], lik["A3 直"]) + 1.0
    c = _cues_for(SIZES["A4 直"][0], 11.0)
    lik = {n: c.parts(*SIZES[n], n, False)["text_size"] for n in ("A3 直", "A4 直", "A5 直")}
    assert lik["A4 直"] > max(lik["A3 直"], lik["A5 直"])


def test_font_grid_rewards_common_sizes_together():
    """內文 10.5 pt、標題 16 pt、小字 9 pt 的 A4：在 A4 下三個都落在常用字級上；換到 A5（× 0.707）就都不在格點上。"""
    c = _cues_for(SIZES["A4 直"][0], 10.5, sizes_pt=(16.0, 9.0))
    g4 = c.parts(*SIZES["A4 直"], "A4 直", False)["font_grid"]
    g5 = c.parts(*SIZES["A5 直"], "A5 直", False)["font_grid"]
    assert g4 > g5 + 0.5


def test_margin_likelihood_prefers_common_defaults():
    """左邊界 25.4 mm（英文版 Word 預設）的 A4：換到 A5 是 18 mm、A3 是 36 mm；A4 最像。"""
    c = _cues_for(SIZES["A4 直"][0], 11.0, margin_mm=25.4)
    m = {n: c.parts(*SIZES[n], n, False)["margin"] for n in ("A3 直", "A4 直", "A5 直")}
    assert m["A4 直"] > m["A5 直"] and m["A4 直"] > m["A3 直"]


HOLES_ON = {"weights": {"holes": 1.0}}  # 打孔預設關閉（權重 0、不量）：測試時打開


def test_holes_found_and_give_absolute_scale():
    """ISO 838 兩孔（孔距 80 mm）：打開打孔線索時，在 A5 上找得到，孔距換算後 A5 的似然高於 A4（孔是絕對尺度）；
    「不是打孔」的機率給 0.5（真實照片裡有打孔的紙很少，偵測到的可能是誤判），所以差距有上限。預設關閉時不量。"""
    page = _page(148, 210, 10.5, long_px=1600, seed=5, holes=True, margin_mm=25.4)  # 孔緣到內文要留白（孔周圍不能有墨水）
    cues = sc.measure(page, HOLES_ON)
    assert cues.holes is not None and cues.holes["edge"] == "left"
    assert cues.holes["spacing_frac"] == pytest.approx(80 / 148, rel=0.03)
    h5 = cues.parts(*SIZES["A5 直"], "A5 直", False)["holes"]
    h4 = cues.parts(*SIZES["A4 直"], "A4 直", False)["holes"]
    assert 2.0 < h5 - h4 < 5.0
    assert sc.measure(_page(148, 210, 10.5, long_px=1600, seed=5, margin_mm=25.4), HOLES_ON).holes is None  # 沒打孔就不亂找
    assert sc.measure(page).holes is None  # 預設關閉：不量


@pytest.mark.parametrize("kind", ["square", "dense_block", "bullet"])
def test_holes_reject_squares_blocks_and_bullets(kind):
    """打孔的位置（離左邊 12 mm、上下對稱、間距 80 mm）放的不是圓孔：實心方塊（面積是圓的 1.27 倍、圓度 0.785）、
    密排的粗線字塊、後面接著字的項目符號「●」（孔周圍不能有別的墨水）→ 都不能當成打孔（審查：以前三種都被當成孔）。"""
    s = 6.0  # 像素／mm
    a = np.full((int(297 * s), int(210 * s), 3), 246, np.uint8)
    cx, r = int(12 * s), int(3 * s)
    for yy in (297 / 2 - 40, 297 / 2 + 40):
        cy = int(yy * s)
        if kind == "square":
            cv2.rectangle(a, (cx - r, cy - r), (cx + r, cy + r), (30, 30, 30), -1)
        elif kind == "dense_block":
            for k in range(-r, r, 3):
                cv2.line(a, (cx - r, cy + k), (cx + r, cy + k), (20, 20, 20), 1)
                cv2.line(a, (cx + k, cy - r), (cx + k, cy + r), (20, 20, 20), 1)
        else:
            cv2.circle(a, (cx, cy), r, (30, 30, 30), -1, lineType=cv2.LINE_AA)
            cv2.putText(a, "item text here", (cx + 2 * r, cy + r), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (30, 30, 30), 2)
    assert sc.measure(a, HOLES_ON).holes is None


def test_focus_width_from_subject_distance_pinhole():
    """合成針孔相機：知道相機到畫面中央那點的距離（當成 EXIF 對焦距離）→ 推得的紙寬和真的紙寬相差 3% 內。"""
    page = _page(148, 210, 10.5, long_px=2100, seed=1, blank=True)  # 1 像素 = 0.1 mm
    H, W = page.shape[:2]
    for tilt, az in ((0.0, 0.0), (18.0, 60.0), (28.0, 200.0)):
        R, C, f, iw, ih = _camera(W, H, 26.0, tilt, az, img_long=2000)
        uv = _project(np.array([[0, 0, 0], [W, 0, 0], [W, H, 0], [0, H, 0]], float), R, C, f, iw, ih)
        ray = R[2]  # 光軸方向（世界座標）
        t = -C[2] / ray[2]  # 光軸打到紙面（z = 0）的距離（像素 = 0.1 mm）
        dist_m = t * 0.1 / 1000.0
        out = sc.focus_width_mm({"source": "SubjectDistance", "near_m": dist_m, "far_m": dist_m}, uv, (iw, ih), f, H / W)
        assert out is not None
        assert out["width_mm"] == pytest.approx(148.0, rel=0.03), (tilt, az, out)
        assert out["sigma"] == pytest.approx(0.25)


def test_read_subject_distance_from_exif(tmp_path):
    path = tmp_path / "d.jpg"
    _save(np.full((40, 30, 3), 200, np.uint8), path, f35=26, subject_m=0.32)
    with Image.open(path) as im:
        got = sc.read_focus_exif(im)
    assert got == {"source": "SubjectDistance", "near_m": pytest.approx(0.32), "far_m": pytest.approx(0.32)}
    assert sc.read_focus_exif(Image.fromarray(np.zeros((8, 8, 3), np.uint8))) is None  # 沒有 EXIF


def _apple_makernote(near: float, far: float, order: str = "MM") -> bytes:
    """合成的 Apple MakerNote：「Apple iOS\\0」、版本 1、位元組序、IFD（一個 0x000c rational64s × 2），偏移以 MakerNote 起點為準。"""
    e = ">" if order == "MM" else "<"
    head = b"Apple iOS\x00" + struct.pack(">H", 1) + order.encode()
    ifd_off = len(head)
    data_off = ifd_off + 2 + 12 + 4
    ifd = struct.pack(e + "H", 1) + struct.pack(e + "HHII", 0x000C, 10, 2, data_off) + struct.pack(e + "I", 0)
    data = struct.pack(e + "iiii", int(near * 1000), 1000, int(far * 1000), 1000)
    return head + ifd + data


@pytest.mark.parametrize("order", ["MM", "II"])
def test_apple_focus_distance_range_parsed(order):
    assert sc._apple_focus_range(_apple_makernote(0.28, 0.36, order)) == (pytest.approx(0.28), pytest.approx(0.36))
    assert sc._apple_focus_range(b"Nikon\x00" + b"\x00" * 40) is None


def test_scan_dpi_is_a_trusted_scale():
    """整張圖就是頁面、dpi 是掃描器常見值（300）：頁寬 = 像素 ÷ dpi，A5 掃描檔的似然遠高於 A4。"""
    page = np.full((int(210 / 25.4 * 300), int(148 / 25.4 * 300)), 250, np.uint8)
    cues = sc.measure(page, dpi=300)
    assert cues.dpi is not None and cues.dpi["width_pt"] == pytest.approx(148 * MM, rel=0.01)
    assert cues.parts(*SIZES["A5 直"], "A5 直", False)["dpi"] - cues.parts(*SIZES["A4 直"], "A4 直", False)["dpi"] > 20
    assert sc.measure(page, dpi=72).dpi is None  # 72 dpi 是螢幕預設值，不當成掃描
    assert sc.measure(page, dpi=300, camera=True).dpi is None  # 相機照片的 dpi 沒有意義


# ---------------------------------------------------------------- page_size.decide：長寬比相同一律確認


def test_decide_same_shape_always_confirms_even_when_sure():
    """A 系列的長寬比：沒有尺度線索 → 預選 A4、一律確認，按鈕是同家族的尺寸（A4 第一）。"""
    d = _decide(297 / 210, _a_family_hints())
    assert d["snapped"] and d["name"] == "A4 直"
    assert d["confirm"] is True and d["confirm_reason"] == "same_shape"
    names = [c.name for c in d["choices"]]
    assert names[0] == "A4 直" and set(names) == set(ISO_A)
    assert all(n in ISO_A for n in names)
    assert d["work_aspect"] == pytest.approx(math.sqrt(2), rel=0.002)


def test_decide_text_cue_reorders_buttons_but_keeps_a4():
    """字的大小只是「一般文件大概多大字」的推論（先驗沒有真實統計，大字的 A4 也很常見），所以保守：
    內文 12 pt 的 A5（換算到 A4 是 17 pt）→ 仍然預選 A4（一定要確認），但 A5 排第二個按鈕、A4 的信心值降下來。
    （2026-12-07 審查修正前會預選 A5；同樣的量測也會把 20 pt 的大字 A4 猜成 A6，信心 0.8 以上。）"""
    cues = _cues_for(SIZES["A5 直"][0], 12.0, margin_mm=15.0, sizes_pt=(16.0,))
    d = _decide(210 / 148, _a_family_hints(cues))
    d0 = _decide(210 / 148, _a_family_hints())
    assert d["name"] == "A4 直" and d["confirm"] and d["confirm_reason"] == "same_shape"
    assert [c.name for c in d["choices"][:2]] == ["A4 直", "A5 直"]
    assert d["confidence"] < d0["confidence"] - 0.1  # 字不像 A4 的一般文件：A4 的把握度明顯變低
    # 線索只在家族內重新分配：吸附與否、家族之間的比較不變
    assert d["snapped"] == d0["snapped"] and {c.name for c in d["choices"]} == {c.name for c in d0["choices"]}


def test_decide_a5_10pt_preselects_a4_with_a5_in_top_two():
    """決策邊界（審查要求寫明）：A5 小冊子常見的 10 pt 內文（換算到 A4 是 14.1 pt）→ 預選 A4，A5 在按鈕前兩名。"""
    cues = _cues_for(SIZES["A5 直"][0], 10.0)
    d = _decide(210 / 148, _a_family_hints(cues))
    assert d["name"] == "A4 直" and d["confirm"] is True
    assert "A5 直" in [c.name for c in d["choices"][:2]]


@pytest.mark.parametrize("body_pt", [16.0, 20.0, 24.0])
def test_decide_big_text_a4_is_not_confidently_called_small(body_pt):
    """大字的 A4（公告、公文、手寫，16～24 pt）：不能高信心地猜成 A5、A6（審查：20 pt 的手寫 A4 以前被猜成 A6、信心 0.81）。"""
    cues = _cues_for(SIZES["A4 直"][0], body_pt)
    d = _decide(297 / 210, _a_family_hints(cues))
    assert d["name"] == "A4 直" and d["confirm"] is True
    assert max(c.confidence for c in d["choices"] if c.name != "A4 直") < 0.3


@pytest.mark.parametrize("a", [1.36, 1.39, 1.40, 1.41, 1.43, 1.46])
@pytest.mark.parametrize("body_pt", [9.0, 14.0, 22.0])
def test_scale_cues_never_change_the_verdict(a, body_pt):
    """尺度線索只在家族裡挑大小：吸附、分不出來（ambiguous）、只是接近（near）這些判斷和沒有線索時一樣
    （審查：以前線索把 A4 的信心值從 0.22 分到 0.09，就從「分不出來、先用 A4」變成不吸附）。"""
    hints = {"aspect_error": 0.012 * a, "aspect_error_wide": 0.04 * a, "wide_weight": 0.2}
    d0 = _decide(a, hints)
    d = _decide(a, {**hints, "scale_cues": _cues_for(SIZES["A4 直"][0], body_pt), "page_px": (1400, 1980)})
    assert d["verdict"] == d0["verdict"] and d["snapped"] == d0["snapped"]
    if d0["snapped"]:
        fam = {c.name for c in d0["family_sizes"]} or {d0["name"]}
        assert d["name"] in fam


def test_decide_near_lists_the_whole_family():
    """四角沒把握（不吸附、只是接近 A4）：按鈕列出整個 √2 家族（審查：以前只列前幾名，A6 常不在按鈕裡）。"""
    a = 297 / 210
    d = _decide(a, {"aspect_error": 0.006 * a, "aspect_error_wide": 0.03 * a, "wide_weight": 0.08, "allow_snap": False,
                    "unsure_reason": "測試"})
    assert d["verdict"] == "near" and not d["snapped"] and d["confirm"] is True
    names = [c.name for c in d["choices"]]
    assert names[0] == "A4 直" and set(ISO_A) <= set(names)


def test_vertical_text_is_not_measured():
    """頁面轉了 90°（字是直的）：一行一行橫著量的字高是亂的，不用（審查：以前量到 −27%、還被當成中文）。轉 180° 照常量。"""
    page = _page(210, 297, 11.0, long_px=1800, seed=21)
    up = sc.measure(page)
    side = sc.measure(np.ascontiguousarray(np.rot90(page)))
    flip = sc.measure(np.ascontiguousarray(np.rot90(page, 2)))
    assert up.body_em_px and flip.body_em_px == pytest.approx(up.body_em_px, rel=0.05)
    assert side.body_em_px is None and any("直的" in n for n in side.notes)
    assert not side.informative()


def test_focus_outlier_cannot_push_a_wrong_size():
    """對焦距離寫錯（範圍內但錯的值：推得紙寬 1351 mm，遠超過任何候選）：混合分布的「錯的值」成分讓它幾乎不影響結果
    （審查：以前 A3 信心 0.97）；推得的寬度在候選附近時照樣有用。"""
    c = sc.ScaleCues(page_px=(1400, 1980), params=sc._p(None))
    c.focus = {"width_mm": 1351.0, "sigma": 0.25, "source": "SubjectDistance"}
    ll = {n: c.loglik(*SIZES[n], n, False)[0] for n in ("A3 直", "A4 直", "A5 直")}
    assert max(ll.values()) - min(ll.values()) < 0.2
    d = _decide(297 / 210, _a_family_hints(c, page_px=(1400, 1980)))
    assert d["name"] == "A4 直" and d["confidence"] < 0.7
    c.focus = {"width_mm": 150.0, "sigma": 0.25, "source": "SubjectDistance"}
    ll = {n: c.loglik(*SIZES[n], n, False)[0] for n in ("A3 直", "A4 直", "A5 直")}
    assert ll["A5 直"] > ll["A4 直"] > ll["A3 直"]


def test_decide_trusted_dpi_does_not_ask():
    page = np.full((int(210 / 25.4 * 300), int(148 / 25.4 * 300)), 250, np.uint8)
    cues = sc.measure(page, dpi=300)
    d = _decide(210 / 148, _a_family_hints(cues, scale_trusted=True))
    assert d["name"] == "A5 直" and d["confirm"] is False and d["scale_trusted"] is True


def test_decide_family_of_one_is_not_forced_to_ask():
    """Letter 的長寬比沒有同家族的其他尺寸：照舊依信心值決定要不要問。"""
    d = _decide(279.4 / 215.9, {"aspect_error": 0.004, "aspect_error_wide": 0.03, "wide_weight": 0.05})
    assert d["name"] == "Letter 直" and len(d["family_sizes"]) == 1
    assert d["confirm_reason"] in ("", "low_confidence")


def test_decide_nonstandard_not_snapped_and_asks():
    d = _decide(1.0, {"aspect_error": 0.004, "aspect_error_wide": 0.03, "wide_weight": 0.05})
    assert not d["snapped"] and d["confirm"] is True and d["confirm_reason"] == "low_confidence"


# ---------------------------------------------------------------- ② 端到端（只跑①②）


def test_a5_photo_with_clear_text_lists_a5_second(tmp_path):
    """A5 小冊子（內文 12 pt、標題 18 pt、邊界 15 mm）拍成照片：長寬比和 A4 相同，一定請使用者確認；
    字的大小只排按鈕順序（保守，見 test_decide_text_cue_reorders_buttons_but_keeps_a4）：預選 A4，A5 是第二個按鈕。
    （2026-12-07 審查修正：期望從「預選 A5」改成這樣；以前的設定在獨立的合成照片上把大字的 A4 猜成 A5、A6。）"""
    page = _page(148, 210, 12.0, heading_pt=18.0, margin_mm=15.0, long_px=1800, seed=11)
    img, *_ = _photo(page, 11)
    spec = _run(tmp_path, img, "a5.jpg", f35=26)
    assert spec.size_name == "A4 直"
    assert spec.size_confirm is True and spec.size_confirm_reason == "same_shape"
    assert [c["name"] for c in spec.size_choices[:2]] == ["A4 直", "A5 直"]
    assert {c["name"] for c in spec.size_choices} >= {"A4 直", "A3 直", "A5 直", "A6 直", "B5 直（JIS）"}
    assert spec.size_cues.get("body_em_frac") and spec.size_cues.get("script") == "latin"
    assert "請確認" in " ".join(spec.notes)


def _scan_jpeg(path: Path, w_mm: float, dpi: int = 300) -> None:
    """整頁掃描影像（長寬比 √2、沒有相機 EXIF、檔案標 dpi）：寬 w_mm、白紙上有虛構內文。"""
    h_mm = w_mm * math.sqrt(2)
    pg = _page(w_mm, h_mm, 11.0, long_px=int(round(h_mm * dpi / 25.4)), seed=3)
    pg = np.clip(pg.astype(np.float32) + np.random.default_rng(1).normal(0, 4, pg.shape), 0, 255).astype(np.uint8)
    Image.fromarray(pg).save(path, "JPEG", quality=90, dpi=(dpi, dpi))


def _run_file(tmp_path: Path, path: Path):
    cfg = _cfg()
    store = Store(tmp_path / (path.stem + "-job"))
    doc = s1_input.run(path, path.name, Intent(), cfg, store)
    return s2_page.run(doc, 0, cfg, [], store)


@pytest.mark.parametrize("w_mm", [190.0, 230.0])
def test_scan_dpi_not_matching_a_standard_is_not_trusted(tmp_path, w_mm):
    """掃描檔標 300 dpi，但像素 ÷ dpi 換算成 190 mm、230 mm 寬（不是任何規格）：dpi 不可信（手機掃描 App 常這樣），
    照一般照片處理，一定請使用者確認，不能悄悄套成 B5、A4（審查：以前信心 0.989、不問）。"""
    p = tmp_path / f"scan{int(w_mm)}.jpg"
    _scan_jpeg(p, w_mm)
    spec = _run_file(tmp_path, p)
    assert spec.size_confirm is True
    assert spec.page_width_pt.confidence < 0.9
    assert spec.size_cues.get("dpi") is None
    assert spec.size_cues.get("dpi_rejected", {}).get("width_mm") == pytest.approx(w_mm, rel=0.01)
    assert "dpi" in " ".join(spec.notes)


def test_scan_dpi_matching_a5_is_trusted(tmp_path):
    """同樣的掃描檔，寬 148 mm（剛好是 A5）：dpi 可信，判成 A5、不必問。"""
    p = tmp_path / "scan148.jpg"
    _scan_jpeg(p, 148.0)
    spec = _run_file(tmp_path, p)
    assert spec.size_name == "A5 直" and spec.size_confirm is False
    assert spec.size_cues.get("dpi") and not spec.size_cues.get("dpi_rejected")


def test_photo_without_cues_defaults_to_a4_and_asks(tmp_path):
    """白紙（沒有字、沒有打孔、沒有對焦距離）：照舊用最常見的 A4，而且一定請使用者確認。"""
    page = _page(148, 210, 10.5, long_px=1600, seed=2, blank=True)
    img, *_ = _photo(page, 2)
    spec = _run(tmp_path, img, "blank.jpg", f35=26)
    assert spec.size_name == "A4 直"
    assert spec.size_confirm is True and spec.size_confirm_reason == "same_shape"
    assert spec.size_choices[0]["name"] == "A4 直"


def test_photo_subject_distance_moves_toward_true_size(tmp_path):
    """白紙、但 EXIF 有 SubjectDistance（合成：相機到畫面中央那點的真實距離）：推得的紙寬約 148 mm，A5 的信心值明顯上升；
    對焦距離的誤差給得保守（σ 0.25），單獨一個線索還贏不過「A4 最常見」的先驗（6 : 1），一樣請使用者確認。"""
    page = _page(148, 210, 10.5, long_px=2100, seed=4, blank=True)  # 1 像素 = 0.1 mm
    img, uv, f, C, R = _photo(page, 4, f35=26.0, tilt=16.0, az=40.0)
    dist_m = (-C[2] / R[2][2]) * 0.1 / 1000.0
    spec = _run(tmp_path, img, "focus.jpg", f35=26, subject_m=round(dist_m, 3))
    assert spec.size_cues["focus"]["source"] == "SubjectDistance"
    assert spec.size_cues["focus"]["width_mm"] == pytest.approx(148, rel=0.03)
    assert spec.size_confirm is True  # 對焦距離不夠準，不算可信的絕對尺度
    conf = {c["name"]: c["confidence"] for c in spec.size_choices}
    base = _run(tmp_path, img, "nofocus.jpg", f35=26)
    conf0 = {c["name"]: c["confidence"] for c in base.size_choices}
    assert conf["A5 直"] > 2 * conf0["A5 直"] and conf["A5 直"] > conf["A3 直"]


def test_nonstandard_card_not_snapped(tmp_path):
    page = _page(200, 200, 11.0, long_px=1600, seed=6)
    img, *_ = _photo(page, 6)
    spec = _run(tmp_path, img, "square.jpg", f35=26)
    assert spec.size_name == "" and spec.size_basis == "measured"
    assert spec.size_confirm is True


def test_user_size_not_asked(tmp_path):
    page = _page(148, 210, 12.0, long_px=1600, seed=7)
    img, *_ = _photo(page, 7)
    spec = _run(tmp_path, img, "user.jpg", f35=26, known=PhysicalSize(width=148, height=210, unit="mm"))
    assert spec.size_basis == "user" and spec.size_confirm is False and spec.size_choices == []
    assert spec.size_name == "A5 直"  # 使用者選了標準尺寸：記下名稱


def test_same_family_correction_keeps_working_image(tmp_path):
    """同家族改選（A4 → A5）：工作影像位元組不變、geometry_key 不變（③辨識不必重跑），頁面長寬比改成 A5 的確切值，不再詢問。"""
    page = _page(148, 210, 10.0, long_px=1600, seed=8, blank=True)
    img, *_ = _photo(page, 8)
    path = tmp_path / "fam.jpg"
    _save(img, path, 26)
    cfg = _cfg()
    store = Store(tmp_path / "fam-job")
    doc = s1_input.run(path, "fam.jpg", Intent(), cfg, store)
    a = s2_page.run(doc, 0, cfg, [], store)
    assert a.size_name == "A4 直" and a.size_confirm
    fix = Correction(id="u-size", target_stage=2, page_index=0, field="size", new_value={"width": 148, "height": 210, "unit": "mm"}, source="user")
    b = s2_page.run(doc, 0, cfg, [fix], store)
    assert b.size_basis == "user" and b.size_name == "A5 直" and b.size_confirm is False
    assert s2_page.geometry_key(b) == s2_page.geometry_key(a)
    assert b.working_image_size == a.working_image_size
    assert store.read_blob(b.working_image) == store.read_blob(a.working_image)
    assert b.aspect_ratio == pytest.approx(SIZES["A5 直"][1] / SIZES["A5 直"][0])
    assert _mm(b) == (pytest.approx(148, abs=0.5), pytest.approx(210, abs=0.5))


def test_native_pdf_and_screenshot_never_ask(tmp_path):
    cfg = _cfg()
    pdfs = sorted(FIX.glob("*.pdf"))
    assert pdfs
    store = Store(tmp_path / "pdf-job")
    doc = s1_input.run(pdfs[0], pdfs[0].name, Intent(), cfg, store)
    spec = s2_page.run(doc, 0, cfg, [], store)
    assert spec.size_confirm is False and spec.size_choices == [] and spec.size_cues == {}
    shot = np.full((900, 1600, 3), 255, np.uint8)
    cv2.putText(shot, "Settings", (60, 120), cv2.FONT_HERSHEY_SIMPLEX, 2.0, (30, 30, 30), 3)
    p = tmp_path / "shot.png"
    Image.fromarray(shot).save(p)
    store = Store(tmp_path / "shot-job")
    doc = s1_input.run(p, "shot.png", Intent(), cfg, store)
    if doc.pages[0].input_type.value == InputType.SCREENSHOT:
        spec = s2_page.run(doc, 0, cfg, [], store)
        assert spec.size_confirm is False and spec.size_choices == []


def test_scale_cues_can_be_switched_off(tmp_path):
    page = _page(148, 210, 12.0, heading_pt=18.0, long_px=1600, seed=9)
    img, *_ = _photo(page, 9)
    spec = _run(tmp_path, img, "off.jpg", f35=26, size_use_scale_cues=False)
    assert spec.size_name == "A4 直" and spec.size_cues == {} and spec.size_confirm is True
