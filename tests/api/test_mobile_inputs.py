"""手機的輸入：EXIF 方向、HEIC、沒有相機資訊的照片。

- EXIF 方向：手機直拍的 JPEG 常是「橫的像素＋Orientation=6（或 8）」。合成一張直式的照片（虛構的 fixture 文件拍在桌上），
  像素先轉成橫的，再寫進 Orientation，上傳後確認①～⑦與網頁用到的影像全程都是直的：
  ①的像素尺寸、②的原圖尺寸與四角、未攤平的原圖（kind=source，網頁拖四角用）、攤平後的工作影像、③的文字行方向、
  ⑤⑥的頁面方向、⑦有分數、成品渲染（kind=result）是直式。
- HEIC、AVIF：以內容判斷，上傳直接回 422 與白話說明（不建立工作）；①本身也給同一句說明（命令列的路徑）。
- 沒有相機資訊：網頁縮小大照片時 EXIF 可能遺失，①要能只靠影像內容判斷出是照片。
不放任何真實照片。UVDoc 權重不下載（MORTISE_OFFLINE=1）。
"""

from __future__ import annotations

import importlib
import io
import os
import sys
import time
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_photo_pipeline import FLAT_GT, flat_photo  # noqa: E402

from mortise.artifacts import ElementList, InputType, Intent, PageSpec, SourceDoc, StyledDoc  # noqa: E402
from mortise.config import Config  # noqa: E402
from mortise.pipeline.store import Store  # noqa: E402
from mortise.stages import s1_input  # noqa: E402

# 合成的 HEIC／AVIF 檔頭（ISO BMFF 的 ftyp 方塊：主品牌＋相容品牌），後面接一些不相干的位元組
HEIC_HEAD = b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00mif1heic" + b"\x00" * 200
HEIF_GENERIC = b"\x00\x00\x00\x14ftypmif1\x00\x00\x00\x00mif1" + b"\x00" * 200
AVIF_HEAD = b"\x00\x00\x00\x1cftypavif\x00\x00\x00\x00avifmif1miaf" + b"\x00" * 200


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    saved = {k: os.environ.get(k) for k in ("MORTISE_JOBS", "MORTISE_FEEDBACK", "MORTISE_OFFLINE")}
    root = tmp_path_factory.mktemp("mobile-jobs")
    os.environ.update({"MORTISE_JOBS": str(root), "MORTISE_FEEDBACK": str(root / "_feedback"), "MORTISE_OFFLINE": "1"})
    from fastapi.testclient import TestClient

    import mortise.api.app as appmod

    importlib.reload(appmod)
    yield TestClient(appmod.app), root, appmod
    for k, v in saved.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v


def _wait(c, job_id, timeout=300):
    t0 = time.time()
    while time.time() - t0 < timeout:
        st = c.get(f"/api/jobs/{job_id}").json()
        if st["status"] in ("done", "failed"):
            return st
        time.sleep(0.3)
    raise AssertionError("工作逾時")


def _rotated_jpeg(upright: np.ndarray, orientation: int, camera: bool = True) -> bytes:
    """把直的影像存成「轉過的像素＋EXIF Orientation」：看圖軟體依 Orientation 轉回來就是直的。
    6：顯示時要順時針轉 90°（所以像素是逆時針轉過的）；8：顯示時要逆時針轉 90°。"""
    im = Image.fromarray(upright)
    stored = {6: im.transpose(Image.Transpose.ROTATE_90), 8: im.transpose(Image.Transpose.ROTATE_270), 1: im}[orientation]
    exif = Image.Exif()
    exif[274] = orientation
    if camera:
        exif[271], exif[272] = "Fictional", "Phone 1"
    buf = io.BytesIO()
    stored.save(buf, "JPEG", quality=90, exif=exif.tobytes())
    return buf.getvalue()


def _similar(a: Image.Image, b: Image.Image) -> float:
    """兩張圖縮成同樣大小後的灰階相關係數（方向對才會高）。"""
    size = (64, 80)
    x = np.asarray(a.convert("L").resize(size), np.float64).ravel()
    y = np.asarray(b.convert("L").resize(size), np.float64).ravel()
    return float(np.corrcoef(x, y)[0, 1])


@pytest.fixture(scope="module")
def upright():
    return flat_photo()  # 直式 1100×1300（寬×高），紙的四角是 FLAT_GT


@pytest.mark.parametrize("orientation", [6, 8])
def test_exif_orientation_upright_through_all_stages(client, upright, orientation):
    c, _, appmod = client
    data = _rotated_jpeg(upright, orientation)
    with Image.open(io.BytesIO(data)) as raw:
        assert raw.size == (1300, 1100)  # 檔案裡的像素是橫的
    r = c.post("/api/jobs", files={"file": (f"phone-{orientation}.jpg", data, "image/jpeg")}, data={"outputs": "pdf"})
    assert r.status_code == 201, r.text
    job = r.json()["job_id"]
    st = _wait(c, job)
    assert st["status"] == "done", st
    pipe = appmod.JOBS.pipeline(job)

    # ①：類型是照片，像素尺寸是轉正後的（直式）
    doc = pipe.store.load("s1/source_doc", SourceDoc)
    assert doc.pages[0].input_type.value == InputType.PHOTO
    assert doc.pages[0].pixel_size == (1100, 1300)

    # ②：原圖尺寸是直的，四角落在直式照片裡紙的位置；攤平後的頁面也是直式
    spec = pipe.store.load("s2/page-001", PageSpec)
    assert tuple(spec.source_size) == (1100, 1300)
    corners = np.array([[p.x, p.y] for p in spec.source_corners])
    assert np.abs(corners - FLAT_GT).max() < 15, corners.round(1).tolist()
    assert spec.aspect_ratio > 1.2  # 高 ÷ 寬（A4 約 1.41）
    g = c.get(f"/api/jobs/{job}/pages/1/geometry").json()
    assert (g["source"]["width"], g["source"]["height"]) == (1100, 1300)
    # 照片的尺寸推斷交給網頁：依據、推斷、候選（第一個有 verdict）、量到的長寬比、自動採用的門檻
    pg = c.get(f"/api/jobs/{job}/pages").json()[0]
    assert pg["size_basis"] in ("standard", "measured", "assumed") and pg["size_inferred"] is True
    assert pg["size_name"] == spec.size_name and pg["size_auto_accept"] == pytest.approx(0.6)
    assert pg["size_candidates"] and pg["size_candidates"][0].get("verdict") and pg["measured_aspect_ratio"] > 1.2

    # 網頁拖四角用的原圖（未攤平）：直的，而且和直式照片長得一樣
    src = Image.open(io.BytesIO(c.get(f"/api/jobs/{job}/pages/1/image", params={"kind": "source", "width": 440}).content))
    assert src.size == (440, 520)
    up = Image.fromarray(upright)
    assert _similar(src, up) > 0.9
    work = Image.open(io.BytesIO(c.get(f"/api/jobs/{job}/pages/1/image", params={"kind": "original", "width": 400}).content))
    assert work.size[1] > work.size[0] * 1.2  # 攤平後的工作影像是直式

    # ③：文字行是橫著讀的（不是轉了 90° 的直行）
    el = pipe.store.load("s3/page-001", ElementList)
    angles = [abs(((t.quad.angle_deg + 90) % 180) - 90) for t in el.texts if len(t.text) >= 3]
    assert len(angles) >= 5 and float(np.median(angles)) < 3, angles[:10]

    # ⑤⑥⑦：頁面是直式、有分數；成品畫出來也是直式
    styled = pipe.store.load("s5/styled_doc", StyledDoc)
    assert styled.pages[0].height_pt > styled.pages[0].width_pt
    assert c.get(f"/api/jobs/{job}/report").json()["overall_score"] is not None
    res = Image.open(io.BytesIO(c.get(f"/api/jobs/{job}/pages/1/image", params={"kind": "result", "width": 400}).content))
    assert res.size[1] > res.size[0] * 1.2
    assert _similar(res, work) > 0.5  # 成品和攤平後的頁面同一個方向（轉了 90° 的話相關係數接近 0）


@pytest.mark.parametrize("head", [HEIC_HEAD, HEIF_GENERIC])
def test_heic_upload_is_rejected_with_plain_message(client, head):
    c, root, _ = client
    before = {p.name for p in root.iterdir()}
    r = c.post("/api/jobs", files={"file": ("IMG_0001.HEIC", head, "image/heic")}, data={"outputs": "pdf"})
    assert r.status_code == 422
    msg = r.json()["detail"]
    assert "HEIC" in msg and "JPEG" in msg and "最相容" in msg
    assert {p.name for p in root.iterdir()} == before  # 沒有建立工作


def test_heic_named_jpg_is_still_caught(client):
    """副檔名、宣稱的類型都說是 JPEG，內容其實是 HEIC：以內容為準。"""
    c, _, _ = client
    r = c.post("/api/jobs", files={"file": ("photo.jpg", HEIC_HEAD, "image/jpeg")}, data={"outputs": "pdf"})
    assert r.status_code == 422 and "HEIC" in r.json()["detail"]


def test_avif_upload_is_rejected(client):
    c, _, _ = client
    r = c.post("/api/jobs", files={"file": ("a.avif", AVIF_HEAD, "image/avif")})
    assert r.status_code == 422 and "AVIF" in r.json()["detail"]


def test_jpeg_named_heic_is_accepted(client, upright):
    """iOS 轉成 JPEG 後檔名仍可能是 .heic：內容是 JPEG 就照常處理（不看副檔名）。"""
    c, _, _ = client
    r = c.post("/api/jobs", files={"file": ("IMG_0002.heic", _rotated_jpeg(upright, 1), "image/heic")}, data={"outputs": "pdf"})
    assert r.status_code == 201, r.text
    c.delete(f"/api/jobs/{r.json()['job_id']}")


def test_input_stage_explains_heic(tmp_path):
    """命令列的路徑：①也認得 HEIC，給同一句白話說明。"""
    path = tmp_path / "IMG_0003.HEIC"
    path.write_bytes(HEIC_HEAD)
    with pytest.raises(s1_input.InputError) as e:
        s1_input.run(path, path.name, Intent(), Config.load(), Store(tmp_path / "job"))
    assert str(e.value) == s1_input.HEIC_MESSAGE


def test_heif_brand_detection():
    assert s1_input.heif_brand(HEIC_HEAD) == "heic"
    assert s1_input.heif_brand(HEIF_GENERIC) == "heic"
    assert s1_input.heif_brand(AVIF_HEAD) == "avif"
    assert s1_input.heif_brand(b"\x00\x00\x00\x18ftypisom\x00\x00\x00\x00isommp42" + b"\x00" * 40) is None  # MP4 影片
    assert s1_input.heif_brand(b"\xff\xd8\xff\xe0") is None


@pytest.mark.parametrize("camera", [True, False])
def test_photo_without_camera_exif_is_still_a_photo(tmp_path, upright, camera):
    """網頁把大照片縮小重存時 EXIF 可能遺失：①只靠影像內容也要判斷成照片（相機資訊只影響信心值）。"""
    small = np.asarray(Image.fromarray(upright).resize((825, 975), Image.LANCZOS))  # 縮小重存（模擬網頁縮圖）
    path = tmp_path / f"small-{camera}.jpg"
    path.write_bytes(_rotated_jpeg(small, 1, camera=camera))
    doc = s1_input.run(path, path.name, Intent(), Config.load(), Store(tmp_path / f"job-{camera}"))
    assert doc.pages[0].input_type.value == InputType.PHOTO, doc.metadata.get("classify")
    assert ("camera" in doc.metadata) == camera


# ---------------------------------------------------------------------- 兩支手機同時上傳


def test_two_photos_at_once_recognize_one_at_a_time(client, upright, monkeypatch):
    """區網模式下常有兩支手機同時上傳。③量字型用的 FreeType 字型物件整個行程共用一份，兩份工作同時跑③會讓伺服器當掉
    （修之前實測：兩張照片同時上傳，約 7 秒後 malloc／free 記憶體錯誤，3 次都當）。
    這裡確認：預設 2 條工作執行緒時兩份照片都做完，而且③（真的在算的時候）同一時間只有一份。"""
    import threading

    from mortise.stages import s3_recognize

    c, _, appmod = client
    assert appmod.JOBS.pool._max_workers >= 2  # 預設設定：兩份工作可以同時跑
    original = s3_recognize.run
    guard = threading.Lock()
    seen = {"now": 0, "most": 0, "calls": 0}

    def counted(*args, **kwargs):
        with guard:
            seen["now"] += 1
            seen["calls"] += 1
            seen["most"] = max(seen["most"], seen["now"])
        try:
            time.sleep(0.3)  # 讓兩份工作有機會撞在一起
            return original(*args, **kwargs)
        finally:
            with guard:
                seen["now"] -= 1

    monkeypatch.setattr(s3_recognize, "run", counted)
    images = [_rotated_jpeg(upright, 1), _rotated_jpeg(np.ascontiguousarray(upright[:, ::-1]), 1)]  # 兩張不同的照片（不共用快取）
    ids = [c.post("/api/jobs", files={"file": (f"two-{i}.jpg", data, "image/jpeg")}, data={"outputs": "pdf"}).json()["job_id"]
           for i, data in enumerate(images)]
    states = [_wait(c, j) for j in ids]
    assert [s["status"] for s in states] == ["done", "done"], [s.get("error") for s in states]
    assert seen["calls"] == 2
    assert seen["most"] == 1


# ---------------------------------------------------------------------- 區網開啟（python -m mortise serve --lan）


def _decode(matrix, quiet: int = 4, scale: int = 8) -> str:
    import cv2

    n = len(matrix)
    img = np.full(((n + 2 * quiet) * scale,) * 2, 255, np.uint8)
    for y, row in enumerate(matrix):
        for x, v in enumerate(row):
            if v:
                img[(y + quiet) * scale:(y + quiet + 1) * scale, (x + quiet) * scale:(x + quiet + 1) * scale] = 0
    return cv2.QRCodeDetector().detectAndDecode(img)[0]


@pytest.mark.parametrize("text", ["http://192.168.1.23:8000/", "A", "http://172.16.254.254:65535/?job=20261204-abcdef123456",
                                  "中文 http://10.0.0.2:8000/", "x" * 150, "z" * 213])
def test_qr_code_decodes(text):
    """自己畫的 QR code（版本 1～10，含版本 7 以上的版本資訊）用 OpenCV 的解碼器讀得回來。"""
    from mortise.serve import qr_matrix

    m = qr_matrix(text)
    assert len(m) in {17 + 4 * v for v in range(1, 11)}
    assert _decode(m) == text


def test_qr_code_too_long():
    from mortise.serve import qr_matrix

    with pytest.raises(ValueError):
        qr_matrix("x" * 214)


def test_terminal_qr_decodes():
    """終端機版（一個字元上下兩個模組）畫回影像也讀得回來。"""
    from mortise.serve import qr_terminal

    url = "http://192.168.1.23:8000/"
    lines = qr_terminal(url, color=False).split("\n")
    grid = []
    for line in lines:
        top = [ch in "█▀" for ch in line]
        bottom = [ch in "█▄" for ch in line]
        grid += [top, bottom]
    # 預設四周留白 4 個模組（QR code 標準的要求）：上面 4 列、左邊 4 欄都是空的
    assert not any(any(r) for r in grid[:4]) and not any(r[c] for r in grid for c in range(4))
    assert any(grid[4])
    assert _decode(grid, quiet=0) == url
    colored = qr_terminal(url)
    assert colored.startswith("\x1b[30;107m") and "\x1b[0m" in colored  # 白底黑字，深色主題的終端機也掃得到


def test_lan_addresses_are_private():
    import ipaddress

    from mortise.serve import lan_addresses

    for ip in lan_addresses():
        a = ipaddress.ip_address(ip)
        assert a.is_private and not a.is_loopback and not a.is_link_local


def test_lan_endpoint(client, monkeypatch):
    c, _, _ = client
    monkeypatch.delenv("MORTISE_LAN_URLS", raising=False)
    off = c.get("/api/lan").json()
    assert off["lan"] is False and off["qr"] is None and "serve --lan" in off["command"]
    monkeypatch.setenv("MORTISE_LAN_URLS", "http://192.168.1.23:8000/,http://10.0.0.5:8000/")
    on = c.get("/api/lan").json()
    assert on["lan"] is True and on["url"] == "http://192.168.1.23:8000/" and len(on["urls"]) == 2
    rows = on["qr"]["rows"]
    assert on["qr"]["size"] == len(rows) == len(rows[0])
    assert _decode([[ch == "1" for ch in r] for r in rows]) == on["url"]


def test_serve_banner_and_cli(capsys):
    from mortise import cli, serve

    text = serve.banner("0.0.0.0", 8000, ["http://192.168.1.23:8000/"], color=False)
    assert "http://192.168.1.23:8000/" in text and "信任的 Wi-Fi" in text and "█" in text
    assert "淺色背景" in text and "VPN" in text  # 沒有色碼：提醒深色背景可能掃不到；開著 VPN 的提醒
    colored = serve.banner("0.0.0.0", 8000, ["http://192.168.1.23:8000/"], color=True)
    assert "淺色背景" not in colored and "VPN" in colored
    local = serve.banner("127.0.0.1", 8000, [], color=False)
    assert "127.0.0.1:8000" in local and "█" not in local
    with pytest.raises(SystemExit):
        cli.main(["serve", "--help"])
    assert "--lan" in capsys.readouterr().out
