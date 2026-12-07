"""帳本：多程序並行附加不壞檔；墓碑與刪除的先後怎麼排都不會把刪掉的抄回來；刪除後整個學習資料夾搜不到工作 id 與 doc_id 前 16 碼；
保存期限；帳本裡沒有文件文字、檔名、原始字型名稱。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

from mortise.learn import groups, ledger, paths, tombstones

REPO = Path(__file__).resolve().parents[2]
JOB = "20261207-a1b2c3d4e5f6"
DOC = "89abcdef01234567" * 4
ENGINE = "mortise-0.9.0+s1v3.s2v5-cfgabc12345-ocr1a2b3c-uvnone-src0a1b2c3d"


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


def decision(job: str = JOB, doc: str = DOC, **kw) -> dict:
    row = {"v": 2, "t": "2026-12-07T03:12:45Z", "job": job, "doc": doc[:16], "cgroup": "fedcba9876543210", "page": 0,
           "group": "screenshot", "slot": "s5.bold", "schema": "1", "unit": "p001-t-3fa9c2e1#0",
           "rows": [{"stroke_ratio": 0.12, "size_px": 14.0}], "candidates": ["false", "true"], "rule": {"choice": 1, "conf": 0.7},
           "model": None, "ood": False, "final": 1, "by": "rule", "ai": False, "engine": ENGINE, "key": "0a1b2c3d4e5f"}
    row.update(kw)
    return row


def answer(job: str = JOB, doc: str = DOC, **kw) -> dict:
    row = {"v": 2, "t": "2026-12-07T03:12:45Z", "job": job, "doc": doc[:16], "cgroup": "fedcba9876543210", "page": 0,
           "slot": "s5.bold", "unit": "p001-t-3fa9c2e1#0", "answer": "true", "grade": "gold", "source": "user_correction",
           "action": "c-0001"}
    row.update(kw)
    return row


# ---------------------------------------------------------------- 基本


def test_append_read_and_bytes_are_canonical(learn_dir):
    assert ledger.append("decisions", decision())
    assert ledger.append("decisions", dict(reversed(list(decision().items()))))
    lines = paths.ledger_file("decisions", "202612").read_bytes().splitlines()
    assert len(lines) == 2 and lines[0] == lines[1]  # 鍵排序：同樣內容同樣位元組
    rows = list(ledger.read("decisions"))
    assert rows[0]["schema"] == "1" and rows[0]["job"] == JOB
    assert ledger.months("decisions") == ["202612"]
    assert (paths.ledger_file("decisions", "202612").stat().st_mode & 0o077) == 0


def test_rows_go_to_their_utc_month(learn_dir):
    ledger.append_many("decisions", [decision(t="2026-11-30T23:59:59Z"), decision(t="2026-12-01T00:00:00Z"),
                                     decision(t="2027-01-02T10:00:00Z")])
    assert ledger.months("decisions") == ["202611", "202612", "202701"]
    assert len(list(ledger.read("decisions", ["202612"]))) == 1
    assert len(list(ledger.read("decisions"))) == 3


def test_time_is_filled_in(learn_dir):
    row = decision()
    del row["t"]
    assert ledger.append("decisions", row)
    assert list(ledger.read("decisions"))[0]["t"].endswith("Z")


def test_validation_is_all_or_nothing(learn_dir):
    with pytest.raises(ValueError):
        ledger.append_many("decisions", [decision(), decision(text="文件上的字")])
    assert ledger.months("decisions") == []
    with pytest.raises(ValueError):
        ledger.append("health", {"date": "2026-12-07", "slot": "s5.bold", "group": "photo"})
    with pytest.raises(ValueError):
        ledger.append("notes", {"t": "2026-12-07T03:12:45Z"})


def test_reader_skips_broken_and_half_lines(learn_dir):
    ledger.append("decisions", decision())
    f = paths.ledger_file("decisions", "202612")
    with open(f, "ab") as fh:
        fh.write(b'{"v":2,"job":"20261207-')  # 上一個寫入者死在半列
    assert len(list(ledger.read("decisions"))) == 1  # 檔尾的半列不讀
    ledger.append("decisions", decision(page=3))  # 附加前補換行：新列完整
    rows = list(ledger.read("decisions"))
    assert [r["page"] for r in rows] == [0, 3]


# ---------------------------------------------------------------- 並行


def test_concurrent_appends_from_many_processes(learn_dir):
    n_proc, n_rows = 4, 250
    code = """
        import sys
        from mortise.learn import ledger
        p = int(sys.argv[1])
        base = {row!r}
        for i in range({n}):
            r = dict(base, page=p * 1000 + i, rows=[{{"stroke_ratio": i / 1000.0, "size_px": float(p)}}] * 20)
            if i % 50 == 49:
                ledger.append_many("decisions", [dict(r, unit="p001"), r])
            else:
                ledger.append("decisions", r, wait_s=None)
        print("ok", flush=True)
    """.format(row=decision(), n=n_rows)
    env = _env(learn_dir)
    t0 = time.perf_counter()
    procs = [subprocess.Popen([sys.executable, "-c", textwrap.dedent(code), str(p)], env=env, cwd=str(REPO),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for p in range(n_proc)]
    for p in procs:
        out, err = p.communicate(timeout=180)
        assert p.returncode == 0, err
    elapsed = time.perf_counter() - t0
    f = paths.ledger_file("decisions", "202612")
    raw = f.read_bytes()
    assert raw.endswith(b"\n")
    lines = raw.split(b"\n")[:-1]
    per_proc = n_rows + n_rows // 50
    assert len(lines) == n_proc * per_proc
    pages = []
    for ln in lines:
        r = json.loads(ln)  # 每一行都是完整的一列
        pages.append(r["page"])
    for p in range(n_proc):
        got = sorted(x for x in pages if x // 1000 == p)
        assert sorted(set(got)) == list(range(p * 1000, p * 1000 + n_rows))
    print(f"\n[量測] {n_proc} 個程序 × {per_proc} 列並行附加：{elapsed:.2f} 秒（含啟動 Python）")


def test_forget_races_with_an_appending_process(learn_dir):
    """觀察員在另一個程序一直抄這份工作；中途刪除。刪完之後帳本裡一列都不剩，之後的附加全部被擋。"""
    learn_dir.mkdir(parents=True, exist_ok=True)
    code = f"""
        from mortise.learn import ledger
        base = {decision()!r}
        n = refused = 0
        i = 0
        while refused < 20 and i < 20000:
            if ledger.append("decisions", dict(base, page=i % 90000), wait_s=None):
                n += 1
            else:
                refused += 1
            if i == 30:
                print("started", flush=True)
            i += 1
        print("done", n, refused, flush=True)
    """
    p = _spawn(code, learn_dir)
    assert p.stdout.readline().strip() == "started"
    removed = ledger.forget_job(JOB, DOC)
    out, err = p.communicate(timeout=120)
    assert p.returncode == 0, err
    assert out.split()[0] == "done" and int(out.split()[2]) == 20
    assert removed["decisions"] >= 30
    assert [r for r in ledger.read("decisions") if r.get("job") == JOB] == []


# ---------------------------------------------------------------- 刪除與保存期限


def test_forget_job_removes_everything_and_leaves_no_trace(learn_dir):
    other_job, other_doc = "20261207-0f0f0f0f0f0f", "fedcba9876543210" * 4
    ledger.append_many("decisions", [decision(t="2026-11-20T01:00:00Z"), decision(), decision(job=other_job, doc=other_doc)])
    ledger.append_many("answers", [answer(), answer(job=other_job, doc=other_doc)])
    ledger.append("shadow", {"t": "2026-12-07T03:12:45Z", "job": JOB, "slot": "s5.bold", "agree": 3})
    ledger.append("shadow", {"t": "2026-12-07T03:12:45Z", "job": other_job, "slot": "s5.bold", "agree": 1})
    ledger.append("events", {"t": "2026-12-07T03:12:45Z", "kind": "observer_done", "job_hash": paths.salted(JOB)})
    # 審查 F6：doc_id 前 16 碼長得跟加鹽雜湊一樣（16 碼十六進位），格式擋不住；某站若把它寫進事件，刪除時也要清掉
    ledger.append("events", {"t": "2026-12-07T03:12:45Z", "kind": "gate", "sample": DOC[:16]})
    ledger.append("events", {"t": "2026-12-07T03:12:45Z", "kind": "gate", "sample": other_doc[:16]})
    groups.assign(JOB, DOC, [0x0F0F_F0F0_AAAA_5555], [])
    groups.assign(other_job, other_doc, [0x1234_5678_9ABC_DEF0], [])
    counts = ledger.forget_job(JOB, DOC, reason="withdraw")
    assert counts == {"decisions": 2, "answers": 1, "shadow": 1, "groups": 1}
    assert tombstones.is_dead(JOB)
    assert groups.group_of(JOB) is None and groups.group_of(other_job) is not None
    # 別的工作的列都還在
    assert [r["job"] for r in ledger.read("decisions")] == [other_job]
    assert [r["job"] for r in ledger.read("answers")] == [other_job]
    # 規格 8.1 第 10 項：整個學習資料夾搜尋工作 id 與 doc_id 前 16 碼，零筆
    hits = []
    for f in learn_dir.rglob("*"):
        if f.is_file():
            data = f.read_bytes()
            if JOB.encode() in data or DOC[:16].encode() in data:
                hits.append(f.name)
    assert hits == []
    ev = [r for r in ledger.read("events") if r["kind"] == "forget"]
    assert len(ev) == 1 and ev[0]["job_hash"] == paths.salted(JOB) and ev[0]["reason"] == "withdraw"
    # 別的事件留著（別份文件的那一列、觀察員那一列只有加鹽的雜湊）
    assert [r.get("sample") for r in ledger.read("events") if r["kind"] == "gate"] == [other_doc[:16]]
    assert [r for r in ledger.read("events") if r["kind"] == "observer_done"]
    # 之後再抄回來：一律擋下
    assert ledger.append("decisions", decision()) is False
    with pytest.raises(ValueError):
        ledger.forget_job(JOB, DOC, reason="other")


def test_forget_job_writes_the_tombstone_only_after_the_rows_are_gone(learn_dir, monkeypatch):
    """審查 F2：墓碑是最後一步。中間任何一步失敗（或程序死掉）→ 沒有墓碑＝這次刪除沒發生，呼叫端會重做；
    不會留下「有墓碑、帳本列卻還在、也沒有人會再來清」的狀態。"""
    ledger.append_many("decisions", [decision(), decision(t="2026-11-20T01:00:00Z")])

    def boom(*_a, **_k):
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as mp:
        mp.setattr(groups, "forget", boom)
        with pytest.raises(OSError):
            ledger.forget_job(JOB, DOC)
    assert not tombstones.is_dead(JOB)
    counts = ledger.forget_job(JOB, DOC)  # 重做
    assert tombstones.is_dead(JOB) and counts["decisions"] == 0  # 上一次已經刪掉的列不會再算一次
    assert [r for r in ledger.read("decisions") if r.get("job") == JOB] == []


def test_purge_drops_whole_old_months(learn_dir):
    ledger.append("decisions", decision(t="2025-10-15T00:00:00Z"))
    ledger.append("decisions", decision(t="2025-12-15T00:00:00Z"))
    ledger.append("answers", answer(t="2025-10-15T00:00:00Z"))
    ledger.append("decisions", decision(t="2026-12-01T00:00:00Z"))
    now = datetime(2026, 12, 7, tzinfo=timezone.utc)
    removed = ledger.purge(365, now=now)
    # 2025-10 整個月都在 365 天前；2025-12 還有幾天在期限內，整個月檔保留
    assert sorted(removed) == ["answers-202510.jsonl", "decisions-202510.jsonl"]
    assert ledger.months("decisions") == ["202512", "202612"]
    ev = [r for r in ledger.read("events") if r["kind"] == "purge"]
    assert ev and ev[0]["files"] == 2 and ev[0]["keep_days"] == 365
    assert ledger.purge(365, now=now) == []


# ---------------------------------------------------------------- 追蹤 → 判斷列；沒有文字


TRACE_HEADER = {"format": "mortise.trace/2", "artifact": "settings", "key": "0a1b2c3d4e5f60718293", "engine": ENGINE,
                "models": "", "ai": True, "groups": {"0": "screenshot"}}


def trace_row(**kw) -> dict:
    r = {"type": "decision", "slot": "s5.font", "schema": "1", "unit": "p001-t-3fa9c2e1#0", "page": 0, "group": "screenshot",
         "rows": [{"own_score": 0.8}, {"own_score": 0.3}], "candidates": ["Noto Sans CJK TC", "Noto Serif CJK TC"],
         "rule": {"choice": 0, "conf": 0.6}, "model": None, "ood": False, "final": 1, "by": "user", "error": None,
         "user": "Noto Serif CJK TC"}
    r.update(kw)
    return r


def test_decision_from_trace(learn_dir):
    row = ledger.decision_from_trace(trace_row(), TRACE_HEADER, job=JOB, doc_id=DOC, cgroup="fedcba9876543210")
    assert row["doc"] == DOC[:16] and row["key"] == "0a1b2c3d4e5f" and row["ai"] is True and "user" not in row
    assert ledger.append("decisions", row)
    stored = list(ledger.read("decisions"))[0]
    assert stored["final"] == 1 and stored["by"] == "user" and stored["candidates"][1] == "Noto Serif CJK TC"
    with pytest.raises(ValueError):
        ledger.decision_from_trace({"type": "note", "kind": "x", "unit": "p001"}, TRACE_HEADER, job=JOB, doc_id=DOC,
                                   cgroup="fedcba9876543210")


@pytest.mark.parametrize("bad", [
    {"candidates": ["ABCDEF+MyDocFont-Bold", "Noto Serif CJK TC"]},  # 檔案裡的原始字型名稱
    {"candidates": ["MyDocFont-Bold.otf", "Noto Serif CJK TC"]},  # 字型檔名
    {"candidates": ["/Users/someone/Documents/季度報告.pdf", "x"]},  # 路徑、檔名
    {"rows": [{"own_score": 0.8, "line_text": 1.0}, {"own_score": 0.3}]},  # 特徵表以外的欄
    {"unit": "季度報告第一行"},
])
def test_text_filenames_and_raw_font_names_never_reach_the_ledger(learn_dir, bad):
    row = ledger.decision_from_trace(trace_row(**bad), TRACE_HEADER, job=JOB, doc_id=DOC, cgroup="fedcba9876543210")
    with pytest.raises(ValueError):
        ledger.append("decisions", row)
    assert not paths.ledger_dir().exists() or not any(paths.ledger_dir().iterdir())


def test_no_free_text_anywhere_after_a_mixed_session(learn_dir):
    """寫一輪各種列之後掃檔案：所有字串值都是固定格式（編號、雜湊、代碼、時間、本機字型庫名稱、模型 id）。"""
    import re

    ledger.append("decisions", ledger.decision_from_trace(trace_row(), TRACE_HEADER, job=JOB, doc_id=DOC,
                                                          cgroup="fedcba9876543210"))
    ledger.append("answers", answer())
    ledger.append("events", {"t": "2026-12-07T03:12:45Z", "kind": "promoted", "slot": "s5.bold", "model": "s5.bold@3f9a1c2e"})
    ledger.append("shadow", {"t": "2026-12-07T03:12:45Z", "job": JOB, "slot": "s5.bold", "agree": 3, "disagree": 1})
    ok = re.compile(r"^[A-Za-z0-9_.:@#,+\-]{0,240}$|^[A-Za-z0-9 ]{1,64}$")
    for f in paths.ledger_dir().glob("*.jsonl"):
        for ln in f.read_text(encoding="utf-8").splitlines():
            stack = [json.loads(ln)]
            while stack:
                v = stack.pop()
                if isinstance(v, dict):
                    stack.extend(v.values())
                elif isinstance(v, list):
                    stack.extend(v)
                elif isinstance(v, str):
                    assert ok.match(v), (f.name, v)
