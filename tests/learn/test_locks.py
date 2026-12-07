"""四把檔案鎖：重入、等不到就 LockBusy、跨程序互斥、與 mortise/ai/budget.py 的 costs.lock 互斥。"""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest

from mortise.learn import locks, paths

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture()
def learn_dir(tmp_path, monkeypatch):
    d = tmp_path / "learn"
    monkeypatch.setenv(paths.ENV, str(d))
    return d


def _env(learn_dir: Path) -> dict:
    env = dict(os.environ)
    env[paths.ENV] = str(learn_dir)
    env["PYTHONPATH"] = str(REPO) + os.pathsep + env.get("PYTHONPATH", "")
    return env


def _spawn(code: str, learn_dir: Path) -> subprocess.Popen:
    return subprocess.Popen([sys.executable, "-c", textwrap.dedent(code)], env=_env(learn_dir), cwd=str(REPO),
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def _wait_line(p: subprocess.Popen, want: str, timeout: float = 30.0) -> None:
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        line = p.stdout.readline()
        if line.strip() == want:
            return
        if not line and p.poll() is not None:
            raise AssertionError(p.stderr.read())
    raise AssertionError("子程序沒有回報")


def test_unknown_lock_name(learn_dir):
    with pytest.raises(ValueError):
        with locks.hold("other"):
            pass


def test_reentrant_in_same_thread(learn_dir):
    with locks.hold("ledger"):
        assert locks.is_held("ledger")
        with locks.hold("ledger", 0):
            with locks.hold("ledger", 0):
                assert locks.is_held("ledger")
        assert locks.is_held("ledger")
    assert not locks.is_held("ledger")
    assert locks.try_probe("ledger")


def test_other_thread_waits_then_gets_it(learn_dir):
    order: list[str] = []
    got = threading.Event()

    def worker():
        with locks.hold("ledger", 5.0):
            order.append("worker")
            got.set()

    with locks.hold("ledger"):
        t = threading.Thread(target=worker)
        t.start()
        time.sleep(0.15)
        assert not got.is_set()  # 同一個程序的另一條執行緒也要等
        order.append("main")
    t.join(5)
    assert order == ["main", "worker"]


def test_lock_busy_after_wait_across_processes(learn_dir):
    p = _spawn("""
        import time
        from mortise.learn import locks
        with locks.hold("registry"):
            print("held", flush=True)
            time.sleep(3)
    """, learn_dir)
    try:
        _wait_line(p, "held")
        assert not locks.try_probe("registry")
        t0 = time.monotonic()
        with pytest.raises(locks.LockBusy) as ei:
            with locks.hold("registry", 0.3):
                pass
        waited = time.monotonic() - t0
        assert 0.25 <= waited < 1.5, waited
        assert ei.value.name == "registry"
        t0 = time.monotonic()
        with pytest.raises(locks.LockBusy):
            with locks.hold("nightly"):  # 夜間鎖預設不等
                with locks.hold("registry", 0):
                    pass
        assert time.monotonic() - t0 < 0.5
    finally:
        p.wait(10)
    # 程序結束（不論怎麼結束）鎖自動放開
    with locks.hold("registry", 1.0):
        pass


def test_killed_holder_releases_lock(learn_dir):
    p = _spawn("""
        import time
        from mortise.learn import locks
        with locks.hold("ledger"):
            print("held", flush=True)
            time.sleep(60)
    """, learn_dir)
    _wait_line(p, "held")
    assert not locks.try_probe("ledger")
    p.kill()
    p.wait(10)
    with locks.hold("ledger", 2.0):
        pass


def test_mutual_exclusion_counter_across_processes(learn_dir):
    counter = learn_dir / "counter.txt"
    learn_dir.mkdir(parents=True, exist_ok=True)
    counter.write_text("0")
    code = f"""
        from mortise.learn import locks
        p = {str(counter)!r}
        for _ in range(150):
            with locks.hold("ledger", None):
                n = int(open(p).read())
                open(p, "w").write(str(n + 1))
        print("done", flush=True)
    """
    procs = [_spawn(code, learn_dir) for _ in range(4)]
    for p in procs:
        out, err = p.communicate(timeout=120)
        assert p.returncode == 0, err
    assert counter.read_text() == str(4 * 150)


def test_costs_lock_excludes_budget_ledger(learn_dir):
    """學習的花費帳本用 CostLedger(costs_dir, lock=locks/costs.lock)：拿著 learn 的 costs 鎖時，它預扣拿不到鎖。"""
    from mortise.ai.budget import CostLedger

    led = CostLedger(paths.costs_dir(), lock=paths.lock_file("costs"), monthly=True, lock_wait_s=0.1)
    with locks.hold("costs"):
        r = led.reserve(purpose="learn:audit", usd=0.01, job=None)
        assert not r.ok and r.reason == "lock_busy"
    r = led.reserve(purpose="learn:audit", usd=0.01, job=None)
    assert r.ok, r.reason
