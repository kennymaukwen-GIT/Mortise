"""墓碑：寫好之後，任何程序裡的任何寫入者都查得到；只存加鹽的值；補開同意可以解除；期限到了才清。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from datetime import timedelta
from pathlib import Path

import pytest

from mortise.learn import groups, ledger, paths, tombstones

REPO = Path(__file__).resolve().parents[2]
JOB = "20261207-a1b2c3d4e5f6"
DOC = "0123456789abcdef" * 4


@pytest.fixture()
def learn_dir(tmp_path, monkeypatch):
    d = tmp_path / "learn"
    monkeypatch.setenv(paths.ENV, str(d))
    return d


def _run(code: str, learn_dir: Path) -> str:
    env = dict(os.environ)
    env[paths.ENV] = str(learn_dir)
    env["PYTHONPATH"] = str(REPO) + os.pathsep + env.get("PYTHONPATH", "")
    r = subprocess.run([sys.executable, "-c", textwrap.dedent(code)], env=env, cwd=str(REPO), capture_output=True, text=True,
                       timeout=60)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def decision(job: str = JOB, **kw) -> dict:
    row = {"v": 2, "t": paths.iso(), "job": job, "doc": DOC[:16], "cgroup": "fedcba9876543210", "page": 0, "group": "screenshot",
           "slot": "s5.bold", "schema": "1", "unit": "p001-t-3fa9c2e1#0", "rows": [{"stroke_ratio": 0.12}],
           "candidates": ["false", "true"], "rule": {"choice": 1, "conf": 0.7}, "model": None, "ood": False, "final": 1,
           "by": "rule", "ai": False, "engine": "mortise-0.9.0+s1v3-cfgabc-ocr1a2b3c-uvnone-src0a1b2c3d", "key": "0a1b2c3d4e5f"}
    row.update(kw)
    return row


def test_add_lift_and_last_row_wins(learn_dir):
    assert not tombstones.is_dead(JOB)
    tombstones.add(JOB, DOC, "delete")
    assert tombstones.is_dead(JOB)
    assert tombstones.dead_jobs() == {paths.salted(JOB)}
    assert tombstones.dead_docs() == {paths.salted(DOC)}
    tombstones.lift(JOB, DOC)
    assert not tombstones.is_dead(JOB) and tombstones.dead_docs() == set()
    tombstones.add(JOB, None, "withdraw")
    assert tombstones.is_dead(JOB) and tombstones.is_dead_hash(paths.salted(JOB))
    with pytest.raises(ValueError):
        tombstones.add(JOB, None, "because")


def test_file_holds_only_salted_values(learn_dir):
    tombstones.add(JOB, DOC, "delete")
    raw = paths.tombstones_file().read_text(encoding="utf-8")
    assert JOB not in raw and DOC[:16] not in raw
    row = json.loads(raw.splitlines()[0])
    assert row["job"] == paths.salted(JOB) and row["doc"] == paths.salted(DOC) and row["op"] == "add"
    assert (paths.tombstones_file().stat().st_mode & 0o077) == 0


def test_tombstone_written_by_another_process_is_seen_at_once(learn_dir):
    assert not tombstones.is_dead(JOB)  # 先讓這個程序快取「沒有墓碑」
    assert ledger.append("decisions", decision())
    _run(f"""
        from mortise.learn import tombstones
        tombstones.add({JOB!r}, {DOC!r}, "delete")
    """, learn_dir)
    assert tombstones.is_dead(JOB)
    # 每一個寫入點都擋下
    assert ledger.append("decisions", decision()) is False
    assert ledger.append("answers", {"v": 2, "job": JOB, "doc": DOC[:16], "cgroup": "fedcba9876543210", "page": 0, "slot": "s5.bold",
                                     "unit": "p001-t-3fa9c2e1#0", "answer": "true", "grade": "gold", "source": "user_correction",
                                     "action": "c-1"}) is False
    assert ledger.append("shadow", {"job": JOB, "slot": "s5.bold"}) is False
    assert ledger.append_many("decisions", [decision(), decision(job="20261207-ffffffffffff")]) == 1
    assert groups.assign(JOB, DOC, [], []) is None
    assert tombstones.check(JOB) == "tombstone" and not tombstones.may_write(JOB)


def test_tombstone_written_here_is_seen_by_another_process(learn_dir):
    tombstones.add(JOB, DOC, "withdraw")
    out = _run(f"""
        from mortise.learn import ledger, tombstones
        print(tombstones.is_dead({JOB!r}), ledger.append("shadow", {{"job": {JOB!r}}}))
    """, learn_dir)
    assert out == "True False"


def test_check_job_dir_consent(learn_dir, tmp_path):
    jd = tmp_path / "jobs" / JOB
    assert tombstones.check(JOB, jd) == "missing"
    jd.mkdir(parents=True)
    (jd / "job.json").write_text(json.dumps({"consent": {"learn": False}}), encoding="utf-8")
    assert tombstones.check(JOB, jd) == "no_consent"
    (jd / "job.json").write_text("{壞掉", encoding="utf-8")
    assert tombstones.check(JOB, jd) == "no_consent"
    (jd / "job.json").write_text(json.dumps({"consent": {"learn": True}}), encoding="utf-8")
    assert tombstones.check(JOB, jd) is None and tombstones.may_write(JOB, jd)
    tombstones.add(JOB, None, "withdraw")
    assert tombstones.check(JOB, jd) == "tombstone"


def test_half_written_row_does_not_break_the_next(learn_dir):
    tombstones.add("20261207-000000000001", None, "delete")
    with open(paths.tombstones_file(), "ab") as fh:
        fh.write(b'{"v":1,"op":"add","job":"00')  # 上一個寫入者死在半列
    tombstones.add(JOB, None, "delete")
    assert tombstones.is_dead(JOB) and tombstones.is_dead("20261207-000000000001")
    lines = paths.tombstones_file().read_bytes().splitlines()
    assert json.loads(lines[-1])["job"] == paths.salted(JOB)


def test_purge_keeps_jobs_with_recent_rows(learn_dir):
    old, recent = "20251201-aaaaaaaaaaaa", "20251201-bbbbbbbbbbbb"
    now = paths.utcnow()
    t_old = paths.iso(now - timedelta(days=400))
    rows = [
        {"v": 1, "t": t_old, "op": "add", "job": paths.salted(old), "doc": None, "reason": "delete"},
        {"v": 1, "t": t_old, "op": "add", "job": paths.salted(recent), "doc": None, "reason": "withdraw"},
        {"v": 1, "t": paths.iso(now - timedelta(days=3)), "op": "lift", "job": paths.salted(recent), "doc": None, "reason": "consent"},
    ]
    paths.tombstones_file().parent.mkdir(parents=True, exist_ok=True)
    paths.tombstones_file().write_text("".join(json.dumps(r) + "\n" for r in rows) + "not json\n", encoding="utf-8")
    assert tombstones.is_dead(old) and not tombstones.is_dead(recent)
    removed = tombstones.purge(365, now=now)
    assert removed == 2  # 舊的那一列與壞列
    assert not tombstones.is_dead(old)  # 期限過了：連同帳本月檔一起清掉
    assert not tombstones.is_dead(recent)
    assert len(paths.tombstones_file().read_text().splitlines()) == 2
