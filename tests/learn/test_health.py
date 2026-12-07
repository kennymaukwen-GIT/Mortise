"""健康計數：從追蹤算、合併寫入（每天每格一列）、多程序並行加總正確、沒有工作 id；以及忙碌心跳。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from mortise.learn import busy, health, ledger, paths

REPO = Path(__file__).resolve().parents[2]
MID = "s5.bold@3f9a1c2e"


@pytest.fixture()
def learn_dir(tmp_path, monkeypatch):
    d = tmp_path / "learn"
    monkeypatch.setenv(paths.ENV, str(d))
    return d


def tr(unit: str, *, by: str = "rule", model: bool = True, mchoice: int = 1, rchoice: int = 1, ood: bool = False,
       error: str | None = None, group: str = "screenshot", slot: str = "s5.bold") -> dict:
    return {"type": "decision", "slot": slot, "unit": unit, "group": group, "page": 0, "rows": [], "candidates": ["false", "true"],
            "rule": {"choice": rchoice, "conf": 0.6}, "model": {"id": MID, "choice": mchoice, "conf": 0.9} if model else None,
            "ood": ood, "final": mchoice if by == "model" else rchoice, "by": by, "error": error}


def test_counts_from_trace():
    rows = [
        tr("p001-t-00000001#0", by="model", mchoice=1, rchoice=0),  # 模型做主、改了答案
        tr("p001-t-00000001#1", by="model", mchoice=1, rchoice=0),  # 同一行的另一段
        tr("p001-t-00000002#0", by="model", mchoice=1, rchoice=1),  # 模型做主、跟規則一樣
        tr("p001-t-00000003#0", by="rule", ood=True),
        tr("p001-t-00000004#0", by="rule", error="model_error:io"),
        tr("p001-t-00000005#0", by="user", mchoice=1, rchoice=0),
        tr("p002-t-00000006#0", model=False, group="photo"),
        {"type": "note", "kind": "page", "unit": "p001", "values": {"x": 1.0}},
    ]
    out = health.counts_from_trace(rows)
    assert len(out) == 2
    photo, shot = out  # 依 (slot, group, model) 排序
    assert photo == {"slot": "s5.bold", "group": "photo", "model": None, "jobs": 1, "units": 1, "units_by_model": 0,
                     "ood_units": 0, "model_errors": 0, "revert_actions": 0, "units_changed": 0, "lines_changed": 0}
    assert shot["model"] == MID and shot["jobs"] == 1 and shot["units"] == 6
    assert shot["units_by_model"] == 3 and shot["ood_units"] == 1 and shot["model_errors"] == 1
    assert shot["units_changed"] == 2 and shot["lines_changed"] == 1
    assert health.counts_from_trace([]) == []


def test_add_merges_one_row_per_day_and_cell(learn_dir):
    c = health.counts_from_trace([tr("p001-t-00000001#0", by="model", mchoice=1, rchoice=0), tr("p001-t-00000002#0")])
    health.add(c, day="2026-12-07")
    health.add(c, day="2026-12-07")
    health.add(c, day="2026-12-08")
    health.add(c, day="2027-01-01")
    health.add_revert("s5.bold", "screenshot", MID, 3, day="2026-12-07")
    rows = health.read()
    assert [(r["date"], r["jobs"], r["units"]) for r in rows] == [("2026-12-07", 2, 4), ("2026-12-08", 1, 2), ("2027-01-01", 1, 2)]
    assert rows[0]["revert_actions"] == 3 and rows[0]["units_changed"] == 2
    assert ledger.months("health") == ["202612", "202701"]
    assert len(paths.ledger_file("health", "202612").read_text().splitlines()) == 2
    tot = health.totals(rows, slot="s5.bold", model=MID, since="2026-12-08")
    assert tot["jobs"] == 2 and tot["units"] == 4
    with pytest.raises(ValueError):
        health.add(c, day="07/12/2026")
    with pytest.raises(ValueError):
        health.add([{"slot": "s5.bold", "group": "screenshot", "units": -1}])
    health.add([])  # 沒有東西就不寫
    # 檔案裡只有日期、判斷點、分組、模型 id 與次數
    for ln in paths.ledger_file("health", "202612").read_text().splitlines():
        assert set(json.loads(ln)) == {"v", "date", "slot", "group", "model", *health.COUNT_FIELDS}


def test_concurrent_adds_from_processes_sum_correctly(learn_dir):
    code = textwrap.dedent(f"""
        from mortise.learn import health
        c = [{{"slot": "s5.bold", "group": "screenshot", "model": {MID!r}, "jobs": 1, "units": 3, "units_by_model": 1}},
             {{"slot": "s5.font", "group": "photo", "model": None, "jobs": 1, "units": 2}}]
        for i in range(25):
            health.add(c, day="2026-12-07", wait_s=None)
        print("ok", flush=True)
    """)
    env = dict(os.environ, PYTHONPATH=str(REPO))
    env[paths.ENV] = str(learn_dir)
    procs = [subprocess.Popen([sys.executable, "-c", code], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
             for _ in range(4)]
    for p in procs:
        out, err = p.communicate(timeout=120)
        assert p.returncode == 0, err
    rows = {(r["slot"], r["group"]): r for r in health.read()}
    assert len(rows) == 2
    assert rows[("s5.bold", "screenshot")]["jobs"] == 100 and rows[("s5.bold", "screenshot")]["units"] == 300
    assert rows[("s5.bold", "screenshot")]["units_by_model"] == 100
    assert rows[("s5.font", "photo")]["units"] == 200


def test_corrupt_line_is_dropped_on_next_merge(learn_dir):
    health.add([{"slot": "s5.bold", "group": "photo", "jobs": 1, "units": 1}], day="2026-12-07")
    with open(paths.ledger_file("health", "202612"), "ab") as fh:
        fh.write(b"garbage\n")
    health.add([{"slot": "s5.bold", "group": "photo", "jobs": 1, "units": 1}], day="2026-12-07")
    lines = paths.ledger_file("health", "202612").read_text().splitlines()
    assert len(lines) == 1 and json.loads(lines[0])["jobs"] == 2


# ---------------------------------------------------------------- 忙碌心跳


def test_heartbeat_has_no_job_ids_and_tracks_running(learn_dir):
    hb = busy.Heartbeat(request_every_s=10.0)
    assert busy.read() == {"last_request": None, "running": 0, "last_job_end": None, "updated": None}
    assert busy.idle_minutes() is None
    hb.request()
    first = paths.busy_file().read_bytes()
    hb.request()  # 10 秒內第二次：不寫檔
    assert paths.busy_file().read_bytes() == first
    hb.job_started("20261207-a1b2c3d4e5f6")
    hb.job_started("20261207-a1b2c3d4e5f6")  # 同一份重複呼叫不重複計算
    hb.job_started("20261207-000000000002")
    assert busy.read()["running"] == 2 and busy.idle_minutes() == 0.0
    hb.job_finished("20261207-a1b2c3d4e5f6")
    hb.job_finished("20261207-000000000002")
    r = busy.read()
    assert r["running"] == 0 and r["last_job_end"] is not None
    raw = paths.busy_file().read_text()
    assert "20261207" not in raw
    assert set(json.loads(raw)) == {"last_request", "running", "last_job_end", "updated", "pid"}
    idle = busy.idle_minutes(now=time.time() + 31 * 60)
    assert 30.9 < idle < 31.2


def test_dead_server_counts_as_not_running(learn_dir):
    p = subprocess.run([sys.executable, "-c", "import os; print(os.getpid())"], capture_output=True, text=True)
    dead_pid = int(p.stdout)
    paths.busy_file().parent.mkdir(parents=True)
    paths.busy_file().write_text(json.dumps({"last_request": 1.0, "running": 1, "last_job_end": None, "updated": 2.0,
                                             "pid": dead_pid}))
    assert busy.read()["running"] == 0
    assert busy.idle_minutes(now=62.0) == 1.0
    paths.busy_file().write_text("{壞掉")
    assert busy.read()["running"] == 0 and busy.idle_minutes() is None


def test_heartbeat_follows_learn_dir_at_write_time(tmp_path, monkeypatch):
    hb = busy.Heartbeat(request_every_s=0.0)
    monkeypatch.setenv(paths.ENV, str(tmp_path / "a"))
    hb.request()
    monkeypatch.setenv(paths.ENV, str(tmp_path / "b"))
    hb.request()
    assert (tmp_path / "a" / "state" / "busy.json").exists() and (tmp_path / "b" / "state" / "busy.json").exists()
