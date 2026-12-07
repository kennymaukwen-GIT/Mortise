"""刪除與撤回（規格 2.4、3.5、5.1 第 8、15 項；驗收第 10 項）。

- 刪除在回應之前同步做完：寫墓碑、刪學習帳本的列、花費帳本的工作 id 改成 "deleted"、刪回饋資料庫的副本；
  之後在學習資料夾與回饋資料庫裡找不到這份工作的 id 與 doc_id。
- 跑到一半刪除：刪除一回來墓碑就在；流水線停下來時 _run 的 finally 不發「跑完」事件（對照組：正常跑完會發）。
- 事件：訂閱者出錯不影響轉檔；emit 永不阻塞（佇列滿了就丟、記數）。
- 回饋資料庫以（工作、修正單 id）去重；撤回「保留原檔副本」刪掉副本。
只用 tests/fixtures 的虛構檔。
"""

from __future__ import annotations

import importlib
import json
import os
import threading
import time
from pathlib import Path

import pytest

from mortise.api import jobs as J
from mortise.artifacts import Intent, OutputFormat, SourceDoc
from mortise.learn import ledger, paths, tombstones
from mortise.pipeline.runner import user_correction
from mortise.pipeline.store import Store

FIX = Path(__file__).parents[1] / "fixtures" / "slide_basic.pdf"
ENGINE = "mortise-0.9.0+s1v3.s2v5-cfgabc12345-ocr1a2b3c-uvnone-src0a1b2c3d"


def _decision(job: str, doc: str) -> dict:
    return {"v": 2, "t": "2026-12-07T03:12:45Z", "job": job, "doc": doc[:16], "cgroup": "fedcba9876543210", "page": 0,
            "group": "screenshot", "slot": "s5.bold", "schema": "1", "unit": "p001-t-3fa9c2e1#0",
            "rows": [{"stroke_ratio": 0.12, "size_px": 14.0}], "candidates": ["false", "true"], "rule": {"choice": 1, "conf": 0.7},
            "model": None, "ood": False, "final": 1, "by": "rule", "ai": False, "engine": ENGINE, "key": "0a1b2c3d4e5f"}


@pytest.fixture()
def jm(tmp_path):
    m = J.JobManager(tmp_path / "jobs", workers=1, feedback_root=tmp_path / "jobs" / "_feedback")
    yield m
    m.pool.shutdown(wait=True, cancel_futures=True)


def _wait(m: J.JobManager, job: str, timeout: float = 240) -> dict:
    t0 = time.time()
    while time.time() - t0 < timeout:
        st = m.status(job)
        if st["status"] in ("done", "failed"):
            return st
        time.sleep(0.2)
    raise AssertionError("工作逾時")


class _Events:
    """收事件；flush() 發一個記號事件並等它送到（事件依序派送，所以之前的都已經處理完）。"""

    def __init__(self, m: J.JobManager):
        self.m, self.got, self.cv = m, [], threading.Condition()
        m.on("*", self._add)

    def _add(self, e: dict) -> None:
        with self.cv:
            self.got.append(e)
            self.cv.notify_all()

    def flush(self, timeout: float = 10.0) -> list[dict]:
        token = f"flush-{time.monotonic_ns()}"
        self.m.emit("flush", token=token)
        with self.cv:
            assert self.cv.wait_for(lambda: any(e.get("token") == token for e in self.got), timeout)
            return [e for e in self.got if e.get("kind") != "flush"]


def _hits(folder: Path, needles: list[str]) -> list[str]:
    out = []
    for f in folder.rglob("*"):
        if f.is_file():
            data = f.read_bytes()
            if any(n.encode() in data for n in needles):
                out.append(str(f.relative_to(folder)))
    return out


def test_delete_forgets_everything_before_returning(jm):
    ev = _Events(jm)
    job = jm.create(FIX, "slide_basic.pdf", Intent(outputs=[OutputFormat.PPTX]), consent={"learn": True, "keep_copy": True})
    assert _wait(jm, job)["status"] == "done"
    doc_id = Store(jm.root / job).load("s1/source_doc", SourceDoc).doc_id
    # 留下各種痕跡：回饋資料庫（評分、修正單）、學習帳本、花費帳本
    jm.save_feedback(job, {"rating": 4, "page": 1})
    c = user_correction(5, "text", "虛構的標題", element_id="p001-tb-0", page_index=0, n=0)
    jm.record_corrections(job, [c])
    samples = jm.feedback_root / "samples"
    assert len(list(samples.glob(f"{job}__*"))) == 2
    assert ledger.append("decisions", _decision(job, doc_id)) is True
    costs = jm.cost_ledger()
    r = costs.reserve(purpose="pipeline:s3", usd=0.01, job=job)
    costs.settle(r, None, bill="none")
    learn = paths.root()
    assert _hits(learn, [job])  # 刪除前：花費帳本與學習帳本都有這份工作
    events = ev.flush()
    assert any(e["kind"] == "job_done" and e["job"] == job and e["status"] == "done" for e in events)
    assert any(e["kind"] == "feedback" and e["job"] == job for e in events)
    assert any(e["kind"] == "corrections" and e["ids"] == [c.id] for e in events)

    jm.delete(job)
    # 回來的那一刻：墓碑、帳本、花費帳本、回饋資料庫都已經處理好
    assert tombstones.is_dead(job)
    assert not [x for x in ledger.read("decisions") if x.get("job") == job]
    assert list(samples.glob(f"{job}__*")) == []
    assert not (jm.root / job).exists()
    assert _hits(learn, [job, doc_id[:16]]) == []  # 整個學習資料夾搜尋工作 id 與 doc_id 前 16 碼：零筆
    assert _hits(jm.feedback_root, [job]) == []
    cost_rows = [json.loads(line) for f in paths.costs_dir().glob("*.jsonl") for line in f.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert cost_rows and all(x.get("job") == "deleted" for x in cost_rows if x.get("purpose") == "pipeline:s3")
    assert costs.spent(scope="pipeline:") == pytest.approx(0.0)  # 金額保留（這裡結算是 0）
    # 之後任何人要把它抄回帳本：擋下
    assert ledger.append("decisions", _decision(job, doc_id)) is False


def test_delete_mid_run_writes_tombstone_and_emits_no_done_event(jm, monkeypatch):
    started, release = threading.Event(), threading.Event()
    blocking = {"on": True}
    orig = J.JobPipeline._cached

    def slow_cached(self, stage, name, cls, key, fn, page=None):
        if stage == 2 and blocking["on"]:
            started.set()
            release.wait(30)
        return orig(self, stage, name, cls, key, fn, page)

    monkeypatch.setattr(J.JobPipeline, "_cached", slow_cached)
    ev = _Events(jm)
    job = jm.create(FIX, "slide_basic.pdf", Intent(outputs=[OutputFormat.PPTX]), consent={"learn": True, "keep_copy": True})
    assert started.wait(60), "流水線沒有走到②"
    assert job in jm.running
    jm.delete(job)
    # 還在跑，但刪除已經回來：墓碑在、對外當作不存在
    assert tombstones.is_dead(job)
    assert not jm.exists(job)
    with pytest.raises(KeyError):
        jm.status(job)
    blocking["on"] = False
    release.set()
    t0 = time.time()
    while (jm.root / job).exists() and time.time() - t0 < 60:
        time.sleep(0.1)
    assert not (jm.root / job).exists()
    events = ev.flush()
    assert not [e for e in events if e["kind"] == "job_done" and e["job"] == job]
    # 對照組：沒被刪的工作照常發「跑完」
    other = jm.create(FIX, "slide_basic.pdf", Intent(outputs=[OutputFormat.PPTX]))
    assert _wait(jm, other)["status"] == "done"
    events = ev.flush()
    assert [e for e in events if e["kind"] == "job_done" and e["job"] == other][0]["outputs_only"] is False


def test_delete_queued_job_never_runs(jm, monkeypatch):
    """排隊中（還沒開始跑）就刪除：工作不會跑、不發事件，墓碑照寫。"""
    gate = threading.Event()
    orig = J.JobManager._run

    def late_run(self, job_id, outputs_only=False):
        gate.wait(30)
        return orig(self, job_id, outputs_only)

    monkeypatch.setattr(J.JobManager, "_run", late_run)
    ev = _Events(jm)
    job = jm.create(FIX, "slide_basic.pdf", Intent(outputs=[OutputFormat.PPTX]), consent={"learn": True})
    jm.delete(job)
    assert tombstones.is_dead(job) and not (jm.root / job).exists()
    gate.set()
    jm.pool.shutdown(wait=True)
    assert not [e for e in ev.flush() if e.get("job") == job]


def test_delete_via_api_tombstone_before_response(tmp_path_factory):
    os.environ["MORTISE_JOBS"] = str(tmp_path_factory.mktemp("jobs"))
    import mortise.api.app as appmod
    from fastapi.testclient import TestClient

    importlib.reload(appmod)
    c = TestClient(appmod.app, client=("127.0.0.1", 50000), base_url="http://127.0.0.1:8000")
    assert c.get("/api/learn/status").json()["owner"] is True
    with FIX.open("rb") as f:
        r = c.post("/api/jobs", files={"file": ("slide_basic.pdf", f, "application/pdf")},
                   data={"outputs": "pptx", "learn": "true", "keep_copy": "true"})
    job = r.json()["job_id"]
    t0 = time.time()
    while c.get(f"/api/jobs/{job}").json()["status"] not in ("done", "failed") and time.time() - t0 < 240:
        time.sleep(0.3)
    got: list[dict] = []
    appmod.JOBS.on("download", got.append)
    assert c.get(f"/api/jobs/{job}/download/pptx").status_code == 200
    c.post(f"/api/jobs/{job}/feedback", json={"rating": 5})
    assert list((appmod.JOBS.feedback_root / "samples").glob(f"{job}__*"))
    assert c.delete(f"/api/jobs/{job}").status_code == 204
    assert tombstones.is_dead(job)  # 回應之前就寫好了
    assert list((appmod.JOBS.feedback_root / "samples").glob(f"{job}__*")) == []
    assert c.get(f"/api/jobs/{job}").status_code == 404
    t0 = time.time()
    while not got and time.time() - t0 < 5:
        time.sleep(0.05)
    assert got and got[0]["job"] == job and got[0]["format"] == "pptx" and set(got[0]) == {"kind", "t", "job", "format"}


def test_events_never_block_and_listener_errors_are_contained(jm):
    hold = threading.Event()

    def boom(_e):
        raise RuntimeError("訂閱者壞掉")

    def stuck(_e):
        hold.wait(30)

    jm.on("job_done", boom)
    jm.on("*", stuck)
    try:
        t0 = time.perf_counter()
        for i in range(J.EVENT_QUEUE_MAX + 300):
            jm.emit("noise", n=i)
        elapsed = time.perf_counter() - t0
        assert elapsed < 1.0  # 永不阻塞
        assert jm.events_missed >= 250
    finally:
        hold.set()
    # 訂閱者丟例外不影響轉檔
    job = jm.create(FIX, "slide_basic.pdf", Intent(outputs=[OutputFormat.PPTX]))
    assert _wait(jm, job)["status"] == "done"


def test_emit_without_listeners_is_free(jm):
    t0 = time.perf_counter()
    for _ in range(10000):
        jm.emit("noise")
    assert time.perf_counter() - t0 < 0.5 and jm.events_missed == 0 and jm._event_thread is None


def test_dataset_dedupes_corrections_and_withdraw_keep_copy(jm):
    job = jm.create(FIX, "slide_basic.pdf", Intent(outputs=[OutputFormat.PPTX]), consent={"learn": False, "keep_copy": True})
    assert _wait(jm, job)["status"] == "done"
    cs = [user_correction(5, "text", f"虛構 {i}", element_id=f"p001-tb-{i}", page_index=0, n=i) for i in range(3)]
    jm.record_corrections(job, cs)
    jm.record_corrections(job, cs)  # 重送同一批（例如兩個分頁）
    jm.record_corrections(job, cs[:1])
    fb = next((jm.feedback_root / "samples").glob(f"{job}__*.feedback.json"))
    data = json.loads(fb.read_text(encoding="utf-8"))
    assert [x["id"] for x in data["corrections"]] == [c.id for c in cs]
    # 撤回「保留原檔副本」：副本與回饋檔刪掉；之後的回饋不再寫進回饋資料庫
    jm.set_consent(job, keep_copy=False)
    assert list((jm.feedback_root / "samples").glob(f"{job}__*")) == []
    assert jm.status(job)["allow_training"] is False
    jm.save_feedback(job, {"rating": 3})
    assert list((jm.feedback_root / "samples").glob(f"{job}__*")) == []
    assert jm.forget_dataset(job) == 0


def test_forget_dataset_counts_and_ignores_other_jobs(jm, tmp_path):
    samples = jm.feedback_root / "samples"
    samples.mkdir(parents=True)
    a, b = "20261207-aaaaaaaaaaaa", "20261207-bbbbbbbbbbbb"
    for j in (a, b):
        (samples / f"{j}__x.pdf").write_bytes(b"%PDF-1.4 synthetic")
        (samples / f"{j}__x.feedback.json").write_text("{}", encoding="utf-8")
    assert jm.forget_dataset(a) == 2
    assert sorted(p.name for p in samples.iterdir()) == [f"{b}__x.feedback.json", f"{b}__x.pdf"]
    assert jm.forget_dataset("../evil") == 0


def test_model_error_is_reported_once_per_job(jm, caplog):
    """狀態每秒被輪詢好幾次、每次都重算模型組：同一個模型問題，log 只記一次，事件每份工作只發一次。"""
    import logging

    ev = _Events(jm)
    caplog.set_level(logging.WARNING, logger="mortise.api.jobs")
    for job in ("20261207-aaaaaaaaaaaa", "20261207-aaaaaaaaaaaa", "20261207-bbbbbbbbbbbb"):
        for _ in range(3):
            jm._model_error(job)("s5.bold", "screenshot", "sha256")
    got = [e for e in ev.flush() if e["kind"] == "model_error"]
    assert [e["job"] for e in got] == ["20261207-aaaaaaaaaaaa", "20261207-bbbbbbbbbbbb"]
    assert len([r for r in caplog.records if "s5.bold" in r.getMessage()]) == 1


# ---------------------------------------------------------------- 審查 F2：清學習紀錄失敗時，不可以當作刪除成功


def _disk_full(*_a, **_k):
    import errno

    raise OSError(errno.ENOSPC, "No space left on device")


@pytest.mark.parametrize("where", ["tombstone", "rewrite", "costs", "dataset"])
def test_delete_that_cannot_forget_keeps_the_job_and_can_be_retried(jm, monkeypatch, where):
    """墓碑寫不進去、帳本改寫失敗、花費帳本改不了、回饋資料庫刪不掉（例如磁碟滿了）：
    delete() 丟 DeleteIncomplete、工作資料夾留著（doc_id 才算得出來）、對外仍當作不存在；問題排除後再刪一次就乾淨了。"""
    job = jm.create(FIX, "slide_basic.pdf", Intent(outputs=[OutputFormat.PPTX]), consent={"learn": True, "keep_copy": True})
    assert _wait(jm, job)["status"] == "done"
    doc_id = Store(jm.root / job).load("s1/source_doc", SourceDoc).doc_id
    assert ledger.append("decisions", _decision(job, doc_id)) is True
    jm.save_feedback(job, {"rating": 4, "page": 1})
    target = {"tombstone": (tombstones, "add"), "rewrite": (ledger, "_rewrite_without"),
              "costs": (type(jm.cost_ledger()), "mark_deleted"), "dataset": (J.JobManager, "forget_dataset")}[where]
    with monkeypatch.context() as mp:
        mp.setattr(*target, _disk_full)
        with pytest.raises(J.DeleteIncomplete):
            jm.delete(job)
    assert (jm.root / job / "job.json").exists()  # 資料夾還在：之後還算得出 doc_id、還能重做
    assert not jm.exists(job) and jm.deletable(job)  # 對外已經當作刪除了，但可以再送一次刪除
    if where in ("tombstone", "rewrite"):
        assert not tombstones.is_dead(job)  # 墓碑是最後一步：沒做完就沒有墓碑，不會留下「有墓碑、帳本列卻還在」
    jm.delete(job)  # 問題排除後重試
    assert tombstones.is_dead(job) and not (jm.root / job).exists() and not jm.deletable(job)
    assert _hits(paths.root(), [job, doc_id[:16]]) == []
    assert list((jm.feedback_root / "samples").glob(f"{job}__*")) == []


def test_failed_delete_of_a_running_job_does_not_remove_the_folder_when_it_stops(jm, monkeypatch):
    """跑到一半刪除、清帳本失敗：流水線停下來時（_run 的 finally）不可以把資料夾刪掉——不然就沒有人能再清帳本了。"""
    started, release = threading.Event(), threading.Event()
    orig = J.JobPipeline._cached

    def slow_cached(self, stage, name, cls, key, fn, page=None):
        if stage == 2:
            started.set()
            release.wait(30)
        return orig(self, stage, name, cls, key, fn, page)

    monkeypatch.setattr(J.JobPipeline, "_cached", slow_cached)
    ev = _Events(jm)
    job = jm.create(FIX, "slide_basic.pdf", Intent(outputs=[OutputFormat.PPTX]), consent={"learn": True})
    assert started.wait(60)
    with monkeypatch.context() as mp:
        mp.setattr(tombstones, "add", _disk_full)
        with pytest.raises(J.DeleteIncomplete):
            jm.delete(job)
    release.set()
    t0 = time.time()
    while job in jm.running and time.time() - t0 < 60:
        time.sleep(0.05)
    assert job not in jm.running
    assert (jm.root / job / "job.json").exists()
    assert not [e for e in ev.flush() if e["kind"] == "job_done" and e["job"] == job]  # 被要求刪除的工作不發「跑完」
    jm.delete(job)
    assert tombstones.is_dead(job) and not (jm.root / job).exists()


def test_purge_retries_unfinished_deletes(jm, monkeypatch):
    """沒有人再送刪除（瀏覽器關了）：每隔幾小時的 purge_expired 會再試一次，成功就刪乾淨。"""
    job = jm.create(FIX, "slide_basic.pdf", Intent(outputs=[OutputFormat.PPTX]), consent={"learn": True})
    assert _wait(jm, job)["status"] == "done"
    with monkeypatch.context() as mp:
        mp.setattr(tombstones, "add", _disk_full)
        with pytest.raises(J.DeleteIncomplete):
            jm.delete(job)
        assert jm.purge_expired() == [] and (jm.root / job).exists()  # 還是寫不進去：留著，下次再試
    assert jm.purge_expired() == [job]
    assert tombstones.is_dead(job) and not (jm.root / job).exists()


def test_delete_api_returns_503_until_it_is_really_done(tmp_path_factory, monkeypatch):
    os.environ["MORTISE_JOBS"] = str(tmp_path_factory.mktemp("jobs"))
    import mortise.api.app as appmod
    from fastapi.testclient import TestClient

    importlib.reload(appmod)
    c = TestClient(appmod.app, client=("127.0.0.1", 50000), base_url="http://127.0.0.1:8000")
    with FIX.open("rb") as f:
        r = c.post("/api/jobs", files={"file": ("slide_basic.pdf", f, "application/pdf")}, data={"outputs": "pptx", "learn": "true"})
    job = r.json()["job_id"]
    t0 = time.time()
    while c.get(f"/api/jobs/{job}").json()["status"] not in ("done", "failed") and time.time() - t0 < 240:
        time.sleep(0.3)
    with monkeypatch.context() as mp:
        mp.setattr(tombstones, "add", _disk_full)
        r = c.delete(f"/api/jobs/{job}")
    assert r.status_code == 503 and "Retry-After" in r.headers  # 網頁的 deleteSoon 看到非 404 會每 3 秒再試
    assert c.get(f"/api/jobs/{job}").status_code == 404  # 對使用者來說已經刪了
    assert not tombstones.is_dead(job)
    assert c.delete(f"/api/jobs/{job}").status_code == 204  # 重試成功
    assert tombstones.is_dead(job)
    assert c.delete(f"/api/jobs/{job}").status_code == 404
