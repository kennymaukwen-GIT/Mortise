"""一份工作多種格式：上傳照片 → 完成 → 送四角修正 → 加 docx_fixed → 只跑⑥⑦。

確認：①～⑤的產物沒有重跑（檔案修改時間與內容雜湊都沒變，進度事件只有⑥⑦）、四角仍是使用者拉的、
兩種格式都能下載、報告兩種格式都有；同一格式再加一次直接回現況；之後再送修正時，後加的格式跟著重新輸出。
合成照片（紙的下緣超出畫面，不放任何真實照片）。UVDoc 權重不下載（MORTISE_OFFLINE=1）。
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
from test_photo_pipeline import CUT_GT, cut_off_photo  # noqa: E402

UPSTREAM = ("s1/source_doc", "s2/page-001", "s3/page-001", "s4/page-001", "s4/layout", "s5/styled_doc")


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    saved = {k: os.environ.get(k) for k in ("MORTISE_JOBS", "MORTISE_FEEDBACK", "MORTISE_OFFLINE")}
    root = tmp_path_factory.mktemp("add-out-jobs")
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


def _jpeg(img: np.ndarray) -> bytes:
    buf = io.BytesIO()
    Image.fromarray(img).save(buf, "JPEG", quality=90)
    return buf.getvalue()


def _snapshot(appmod, job_id):
    """①～⑤每個產物的（檔案修改時間, 內容雜湊, 快取鍵）。"""
    pipe = appmod.JOBS.pipeline(job_id)
    out = {}
    for name in UPSTREAM:
        path = pipe.dir / "artifacts" / f"{name}.json"
        out[name] = (path.stat().st_mtime_ns, pipe.store.hash_of(name), pipe.store.key_of(name))
    return out


@pytest.fixture(scope="module")
def corrected_job(client):
    """照片上傳（輸出 PDF）→ 完成 → 使用者拉四角 → 重跑完成。"""
    c, _, _ = client
    r = c.post("/api/jobs", files={"file": ("cut.jpg", _jpeg(cut_off_photo()), "image/jpeg")}, data={"outputs": "pdf"})
    assert r.status_code == 201, r.text
    job_id = r.json()["job_id"]
    assert _wait(c, job_id)["status"] == "done"
    r = c.post(f"/api/jobs/{job_id}/corrections", json=[{"field": "corners", "page": 1, "value": CUT_GT.tolist()}])
    assert r.status_code == 202, r.text
    assert _wait(c, job_id)["status"] == "done"
    return job_id


def test_add_format_runs_only_export_and_verify(client, corrected_job):
    c, _, appmod = client
    job = corrected_job
    st = c.get(f"/api/jobs/{job}").json()
    assert st["outputs"] == ["pdf"] and st["output_errors"] == {}
    rep0 = c.get(f"/api/jobs/{job}/report").json()
    assert rep0["outputs"][0]["score"] == rep0["overall_score"]  # 只有一種格式：它自己的分數就是整體分數
    before = _snapshot(appmod, job)
    n_events = len(appmod.JOBS.progress[job].events)

    r = c.post(f"/api/jobs/{job}/outputs", json={"format": "docx_fixed"})
    assert r.status_code == 202, r.text
    assert r.json()["outputs"] == ["pdf", "docx_fixed"]
    st = _wait(c, job)
    assert st["status"] == "done", st
    assert st["outputs"] == ["pdf", "docx_fixed"] and st["output_errors"] == {}
    assert st["intent"]["outputs"] == ["pdf"]  # 上傳時的意圖不改（①～⑤的快取鍵含意圖）

    # ①～⑤沒有重跑：產物的檔案修改時間、內容雜湊、快取鍵都沒變；這一次執行只有⑥⑦的事件
    assert _snapshot(appmod, job) == before
    stages = {e.get("stage") for e in appmod.JOBS.progress[job].events[n_events:] if e.get("stage")}
    assert stages == {6, 7}, stages

    # 四角仍是使用者拉的
    g = c.get(f"/api/jobs/{job}/pages/1/geometry").json()
    assert g["user_set"] is True and g["status"] == "user"
    assert np.abs(np.array(g["corners"]) - CUT_GT).max() < 0.05

    # 兩種格式都能下載；報告與預覽也都有
    pdf = c.get(f"/api/jobs/{job}/download/pdf")
    assert pdf.status_code == 200 and pdf.content[:5] == b"%PDF-"
    docx = c.get(f"/api/jobs/{job}/download/docx_fixed")
    assert docx.status_code == 200 and docx.content[:2] == b"PK"
    rep = c.get(f"/api/jobs/{job}/report").json()
    assert [o["format"] for o in rep["outputs"]] == ["pdf", "docx_fixed"]
    assert "docx_fixed" in {fr["format"] for fr in rep["format_reports"]}
    # 各格式自己的分數（網頁顯示畫面上那個格式的）：PDF 的分數不因為多做一種格式而改變；
    # 整體分數以最差的格式為準（最差＋0.1×（平均−最差），⑦寫的分數是小數三位）；工作狀態的 rounds 最後一筆與報告一致
    scores = {o["format"]: o["score"] for o in rep["outputs"]}
    assert all(isinstance(v, float) and 0 <= v <= 1 for v in scores.values()), scores
    assert abs(scores["pdf"] - rep0["overall_score"]) < 0.002
    worst, mean = min(scores.values()), sum(scores.values()) / len(scores)
    assert abs(rep["overall_score"] - (worst + 0.1 * (mean - worst))) < 0.002
    assert rep["rounds"][-1]["score"] == rep["overall_score"] and rep["rounds"][-1]["outputs"] == ["pdf", "docx_fixed"]
    assert rep["rounds"][:-1] == rep0["rounds"]  # 之前的紀錄保留
    pages = c.get(f"/api/jobs/{job}/pages").json()
    assert set(pages[0]["result_images"]) == {"pdf", "docx_fixed"}
    im = c.get(f"/api/jobs/{job}/pages/1/image", params={"kind": "result", "format": "docx_fixed", "width": 400})
    assert im.status_code == 200 and im.headers["content-type"] == "image/png"


def test_same_format_again_returns_current_state(client, corrected_job):
    c, _, appmod = client
    job = corrected_job
    _wait(c, job)
    n_events = len(appmod.JOBS.progress[job].events)
    for fmt in ("pdf", "docx_fixed"):  # 上傳時選的、之前加過的
        r = c.post(f"/api/jobs/{job}/outputs", json={"format": fmt})
        assert r.status_code == 202 and r.json()["status"] == "done"
    time.sleep(0.5)
    assert len(appmod.JOBS.progress[job].events) == n_events  # 沒有排入任何執行


def test_rejects_unknown_format_and_missing_job(client, corrected_job):
    c, _, _ = client
    assert c.post(f"/api/jobs/{corrected_job}/outputs", json={"format": "bmp"}).status_code == 422
    assert c.post("/api/jobs/20260101-000000000000/outputs", json={"format": "pptx"}).status_code == 404


def test_later_correction_reexports_added_format(client, corrected_job):
    """後加的格式之後再送修正時跟著重跑（⑤以後），報告裡仍有兩種格式。"""
    c, _, appmod = client
    job = corrected_job
    _wait(c, job)
    pipe = appmod.JOBS.pipeline(job)
    key_before = pipe.store.key_of("s6/docx_fixed")
    el = c.get(f"/api/jobs/{job}/pages/1/elements").json()
    tb = el["text_boxes"][0]
    r = c.post(f"/api/jobs/{job}/corrections", json=[{"field": "font_size_pt", "value": 30, "element_id": tb["id"], "page": 1}])
    assert r.status_code == 202, r.text
    st = _wait(c, job)
    assert st["status"] == "done", st
    pipe = appmod.JOBS.pipeline(job)
    assert pipe.store.key_of("s6/docx_fixed") != key_before  # 依新的⑤重新輸出
    rep = c.get(f"/api/jobs/{job}/report").json()
    assert [o["format"] for o in rep["outputs"]] == ["pdf", "docx_fixed"]
    assert "docx_fixed" in {fr["format"] for fr in rep["format_reports"]}  # ⑦也驗證了後加的格式
    assert c.get(f"/api/jobs/{job}/download/docx_fixed").status_code == 200


def test_failed_job_refuses_new_format(client):
    """失敗的工作（①打不開截斷的 JPEG）加格式：回 409 與白話說明；格式清單不變、也不整份重跑。"""
    c, _, appmod = client
    broken = _jpeg(cut_off_photo())[:3000]
    r = c.post("/api/jobs", files={"file": ("broken.jpg", broken, "image/jpeg")}, data={"outputs": "pdf"})
    assert r.status_code == 201, r.text
    job = r.json()["job_id"]
    st = _wait(c, job)
    assert st["status"] == "failed", st
    runs = appmod.JOBS.progress[job].run_count
    r = c.post(f"/api/jobs/{job}/outputs", json={"format": "docx_fixed"})
    assert r.status_code == 409, r.text
    assert "沒有完成" in r.json()["detail"]
    time.sleep(0.5)
    st = c.get(f"/api/jobs/{job}").json()
    assert st["status"] == "failed" and st["outputs"] == ["pdf"] and st["output_errors"] == {}
    assert appmod.JOBS.progress[job].run_count == runs  # 沒有重跑


def test_add_format_while_running_keeps_progress_and_reports_once(client):
    """工作還在跑時加格式：狀態不會退回「排隊中、進度 0」，進度不倒退；只在全部（含新格式）做完時才回報完成一次，
    完成時報告裡已經有新格式（網頁不會誤報「沒有做出來」）。"""
    c, _, appmod = client
    img = np.ascontiguousarray(cut_off_photo()[:, ::-1])  # 和其他測試不同的照片
    r = c.post("/api/jobs", files={"file": ("run.jpg", _jpeg(img), "image/jpeg")}, data={"outputs": "pdf"})
    job = r.json()["job_id"]
    t0 = time.time()
    while c.get(f"/api/jobs/{job}").json()["status"] != "running" and time.time() - t0 < 60:
        time.sleep(0.05)
    r = c.post(f"/api/jobs/{job}/outputs", json={"format": "docx_fixed"})
    assert r.status_code == 202, r.text
    assert r.json()["status"] == "running" and r.json()["outputs"] == ["pdf", "docx_fixed"]
    seen = []
    while time.time() - t0 < 300:
        st = c.get(f"/api/jobs/{job}").json()
        seen.append((st["status"], st["progress"]))
        if st["status"] in ("done", "failed"):
            break
        time.sleep(0.1)
    assert st["status"] == "done", st
    progress = [p for _, p in seen]
    assert progress == sorted(progress), seen  # 進度不倒退
    rep = c.get(f"/api/jobs/{job}/report").json()
    assert [o["format"] for o in rep["outputs"]] == ["pdf", "docx_fixed"]  # 宣告完成時新格式已經做好
    finals = [e for e in appmod.JOBS.progress[job].events if e.get("stage") is None and e.get("status") in ("done", "failed")]
    assert len(finals) == 1, finals  # 中間那一次結束時沒有對外宣告完成
    assert appmod.JOBS.progress[job].run_count == 2
