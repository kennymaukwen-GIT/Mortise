"""照片紙張大小的確認（API）：長寬比相同的尺寸一律請使用者確認。

  - GET /pages 回 size_confirm、size_confirm_reason 與 size_choices（同家族的尺寸，第一個是預選）；
  - 送尺寸修正（同家族改選 A4 → A5）後不再詢問，而且③辨識用快取（工作影像不變，不重跑）；
  - 上傳時填了尺寸的照片不詢問。
合成照片（白紙上的深色橫條，針孔相機；不放任何真實照片）。UVDoc 權重不下載（MORTISE_OFFLINE=1）。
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

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "recognition"))
from test_page_size_photo import _photo  # noqa: E402

MM = 72 / 25.4


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    saved = {k: os.environ.get(k) for k in ("MORTISE_JOBS", "MORTISE_FEEDBACK", "MORTISE_OFFLINE")}
    root = tmp_path_factory.mktemp("size-jobs")
    os.environ.update({"MORTISE_JOBS": str(root), "MORTISE_FEEDBACK": str(root / "_feedback"), "MORTISE_OFFLINE": "1"})
    from fastapi.testclient import TestClient

    import mortise.api.app as appmod

    importlib.reload(appmod)
    yield TestClient(appmod.app), appmod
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
        time.sleep(0.2)
    raise AssertionError("工作逾時")


def _jpeg(img: np.ndarray) -> bytes:
    buf = io.BytesIO()
    Image.fromarray(img).save(buf, "JPEG", quality=90)
    return buf.getvalue()


def _upload(c, img: np.ndarray, **form) -> str:
    r = c.post("/api/jobs", files={"file": ("paper.jpg", _jpeg(img), "image/jpeg")}, data={"outputs": "pdf", **form})
    assert r.status_code == 201, r.text
    job_id = r.json()["job_id"]
    st = _wait(c, job_id)
    assert st["status"] == "done", st
    return job_id


@pytest.fixture(scope="module")
def a_family_job(client):
    c, _ = client
    img, _ = _photo(148.0, 210.0, 21, tilt=18.0, az=50.0)  # 長寬比和 A4 相同；沒有尺度線索（橫條不是字）→ 預選 A4
    return _upload(c, img)


def test_pages_ask_with_same_shape_choices(client, a_family_job):
    c, _ = client
    p = c.get(f"/api/jobs/{a_family_job}/pages").json()[0]
    assert p["input_type"] == "photo" and p["size_inferred"] is True
    assert p["size_confirm"] is True and p["size_confirm_reason"] == "same_shape"
    names = [x["name"] for x in p["size_choices"]]
    assert names[0] == p["size_name"]
    assert {"A3 直", "A4 直", "A5 直"} <= set(names) and "Letter 直" not in names
    for x in p["size_choices"]:
        assert set(x) == {"name", "width_pt", "height_pt", "confidence"}
        assert x["height_pt"] / x["width_pt"] == pytest.approx(2 ** 0.5, rel=0.005)


def test_size_correction_stops_asking_and_reuses_recognition(client, a_family_job):
    c, appmod = client
    before = c.get(f"/api/jobs/{a_family_job}/pages").json()[0]
    t0 = time.perf_counter()
    r = c.post(f"/api/jobs/{a_family_job}/corrections", json=[{"field": "size", "value": {"width": 148, "height": 210, "unit": "mm"}}])
    assert r.status_code in (200, 202), r.text
    st = _wait(c, a_family_job)
    seconds = time.perf_counter() - t0
    assert st["status"] == "done", st
    p = c.get(f"/api/jobs/{a_family_job}/pages").json()[0]
    assert p["size_basis"] == "user" and p["size_name"] == "A5 直"
    assert p["size_confirm"] is False and p["size_confirm_reason"] == "" and p["size_choices"] == []
    assert p["source_width_pt"] == pytest.approx(148 * MM, abs=0.5) and p["source_height_pt"] == pytest.approx(210 * MM, abs=0.5)
    # ②重跑（尺寸變了），③辨識用快取：同家族改選時工作影像一個位元組都沒變
    ev = appmod.JOBS.events_since(a_family_job, appmod.JOBS.run_start(a_family_job))
    s2 = [e.get("status") for e in ev if e.get("stage") == 2]
    s3 = [e.get("status") for e in ev if e.get("stage") == 3]
    assert "start" in s2
    assert s3 and set(s3) == {"cached"}, s3
    assert before["width_pt"] != p["width_pt"]
    # ②記下自己推定的頁寬（預選的 A4），使用者改成 A5 也不變：⑤⑦的尺度基準不跟著使用者的尺寸跳（s7_verify.anchor_width_pt）
    from mortise.artifacts import PageSpec
    from mortise.stages import s7_verify

    spec = appmod.JOBS.pipeline(a_family_job).store.load("s2/page-001", PageSpec)
    assert spec.page_width_pt.value == pytest.approx(148 * MM, abs=0.5)
    assert spec.estimated_width_pt == pytest.approx(before["width_pt"], abs=0.5)
    assert s7_verify.anchor_width_pt(spec) == pytest.approx(before["width_pt"], abs=0.5)
    print(f"尺寸改選到結果更新：{seconds:.2f} 秒")


def test_user_size_on_upload_is_not_asked(client):
    c, _ = client
    img, _ = _photo(210.0, 297.0, 22, tilt=15.0, az=120.0)
    job = _upload(c, img, width="210", height="297", unit="mm")
    p = c.get(f"/api/jobs/{job}/pages").json()[0]
    assert p["size_basis"] == "user" and p["size_name"] == "A4 直"
    assert p["size_confirm"] is False and p["size_choices"] == []
