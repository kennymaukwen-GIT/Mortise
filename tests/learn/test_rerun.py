"""暫存複本重跑（mortise/learn/rerun.py；規格 3.1 G4.5、驗收：重跑前後原工作資料夾的雜湊不變，有墓碑或撤回的工作不會被複製）。

用 tests/fixtures/slide_basic.pdf（虛構簡報）跑一份工作，然後：
- 不用模型重跑：⑤的產物與原工作逐位元相同、追蹤在複本裡；原工作資料夾前後雜湊相同；
- 複本只有輸入、job.json、①到④（不含⑤⑥⑦、decisions、labels、ai、feedback）；
- 只輸出 pdf：照樣只重算⑤到⑦，⑤與原工作相同；
- 墓碑、撤回（consent.learn 為假）、工作不見：不複製、回原因；逾時：回 "timeout"；
- 子程序只肯在 rerun() 做的複本裡跑。
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

from mortise.artifacts import Intent, OutputFormat
from mortise.learn import rerun as RR
from mortise.learn import tombstones
from mortise.pipeline import Pipeline

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "slide_basic.pdf"


def _tree_hash(d: Path) -> str:
    h = hashlib.sha256()
    for f in sorted(p for p in d.rglob("*") if p.is_file()):
        h.update(str(f.relative_to(d)).encode())
        h.update(f.read_bytes())
    return h.hexdigest()


@pytest.fixture(scope="module")
def base_job(tmp_path_factory) -> Path:
    """跑好的工作（拿去學：開），另外放上 labels/、feedback/ 等不該被複製的東西。"""
    d = tmp_path_factory.mktemp("rerun-jobs") / "20261207-0a0b0c0d0e0f"
    p = Pipeline(d)
    p.start(FIX, FIX.name, Intent(outputs=[OutputFormat.PPTX]))
    p.state["consent"] = {"learn": True, "keep_copy": False, "cloud": False, "at": "2026-12-07T03:12:45Z", "origin": "owner"}
    p.state["models"] = {}
    p._save_state()
    p.run()
    (d / "labels").mkdir()
    (d / "labels" / "labels.json").write_text("{}", encoding="utf-8")
    (d / "feedback").mkdir(exist_ok=True)
    (d / "feedback" / "x.json").write_text("{}", encoding="utf-8")
    return d


@pytest.fixture()
def job(base_job, tmp_path) -> Path:
    """每個測試一份自己的工作（從跑好的那份複製；工作編號＝資料夾名稱）。"""
    import shutil

    d = tmp_path / "jobs" / base_job.name
    shutil.copytree(base_job, d)
    return d


def test_rerun_without_models_matches_and_leaves_original_untouched(job, tmp_path):
    before = _tree_hash(job)
    res = RR.rerun(job, out_root=tmp_path / "out", pins={}, timeout_s=600)
    assert res.ok and res.reason is None, res
    assert _tree_hash(job) == before
    assert res.dir.parent == tmp_path / "out" and res.dir != job
    orig = (job / RR.STYLED).read_bytes()
    assert res.styled_sha256 == hashlib.sha256(orig).hexdigest()
    assert res.trace is not None and res.trace.is_file()
    head = json.loads(res.trace.read_text(encoding="utf-8").splitlines()[0])
    assert head["models"] == "" and head["ai"] is False
    # 複本裡沒有原工作的⑥⑦以外的私人東西
    assert not (res.dir / "labels").exists() and not (res.dir / "feedback").exists()
    copied = json.loads((res.dir / "job.json").read_text(encoding="utf-8"))
    assert copied["consent"]["learn"] is True and copied["filename"] == FIX.name


def test_copy_has_only_inputs_and_stages_1_to_4(job, tmp_path, monkeypatch):
    """不跑子程序，只看複製的內容。"""
    monkeypatch.setattr(RR.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1, "", ""))
    res = RR.rerun(job, out_root=tmp_path / "out", pins={})
    assert not res.ok and res.reason == "error" and res.dir is not None
    names = set(json.loads((res.dir / "manifest.json").read_text(encoding="utf-8")))
    assert names and all(n.split("/")[0] in ("s1", "s2", "s3", "s4") for n in names)
    arts = {str(p.relative_to(res.dir / "artifacts")) for p in (res.dir / "artifacts").rglob("*.json")}
    assert all(a.split("/")[0] in ("s1", "s2", "s3", "s4") for a in arts)
    for absent in ("decisions", "labels", "ai", "feedback", "added_outputs.json"):
        assert not (res.dir / absent).exists(), absent
    blobs = {p.name for p in (res.dir / "blobs").iterdir()}
    assert blobs and blobs <= {p.name for p in (job / "blobs").iterdir()}
    assert (res.dir / RR.PINS_FILE).read_text(encoding="utf-8") == "{}"


def test_rerun_pdf_only(job, tmp_path):
    res = RR.rerun(job, out_root=tmp_path / "out", pins={}, outputs=["pdf"], timeout_s=600)
    assert res.ok, res
    man = json.loads((res.dir / "manifest.json").read_text(encoding="utf-8"))
    assert "s6/pdf" in man and "s6/pptx" not in man
    assert res.styled_sha256 == hashlib.sha256((job / RR.STYLED).read_bytes()).hexdigest()  # ⑤沒有因為輸出格式改變


def test_same_pins_reuse_the_same_copy_dir(job, tmp_path, monkeypatch):
    monkeypatch.setattr(RR.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1, "", ""))
    a = RR.rerun(job, out_root=tmp_path / "out", pins={})
    b = RR.rerun(job, out_root=tmp_path / "out", pins={})
    c = RR.rerun(job, out_root=tmp_path / "out", pins={"s5.bold": {"screenshot": {"model": "s5.bold@00000000", "sha256": "0" * 64, "tau": 0.5}}})
    assert a.dir == b.dir != c.dir
    assert len(a.dir.name) == 16


@pytest.mark.parametrize("case", ["tombstone", "no_consent", "missing"])
def test_refuses_dead_withdrawn_or_missing_jobs(job, tmp_path, case):
    if case == "tombstone":
        tombstones.add(job.name, None, "delete")
    elif case == "no_consent":
        st = json.loads((job / "job.json").read_text(encoding="utf-8"))
        st["consent"]["learn"] = False
        (job / "job.json").write_text(json.dumps(st), encoding="utf-8")
    else:
        (job / "job.json").unlink()
    res = RR.rerun(job, out_root=tmp_path / "out", pins={})
    assert not res.ok and res.reason == case and res.dir is None
    assert not (tmp_path / "out").exists()  # 什麼都沒複製


def test_old_job_without_consent_is_not_copied(job, tmp_path):
    st = json.loads((job / "job.json").read_text(encoding="utf-8"))
    st.pop("consent")
    (job / "job.json").write_text(json.dumps(st), encoding="utf-8")
    assert RR.rerun(job, out_root=tmp_path / "out", pins={}).reason == "no_consent"


def test_timeout(job, tmp_path):
    res = RR.rerun(job, out_root=tmp_path / "out", pins={}, timeout_s=0.01)
    assert not res.ok and res.reason == "timeout"


def test_ai_mode_follows_the_original_trace(job, tmp_path, monkeypatch):
    seen = []

    def fake_run(cmd, env=None, **k):
        seen.append((cmd[cmd.index("--ai") + 1], env.get("MORTISE_PIPELINE_AI")))
        return subprocess.CompletedProcess(cmd, 1, "", "")

    monkeypatch.setattr(RR.subprocess, "run", fake_run)
    RR.rerun(job, out_root=tmp_path / "out", pins={})
    trace = job / RR.TRACE
    lines = trace.read_text(encoding="utf-8").splitlines()
    head = json.loads(lines[0])
    head["ai"] = True
    trace.write_text("\n".join([json.dumps(head)] + lines[1:]) + "\n", encoding="utf-8")
    RR.rerun(job, out_root=tmp_path / "out", pins={})
    RR.rerun(job, out_root=tmp_path / "out", pins={}, ai="on")  # 不認得的值：一律不用 Claude
    assert seen == [("off", "off"), ("replay", "replay"), ("off", "off")]


def test_child_refuses_a_folder_that_is_not_a_copy(job):
    before = _tree_hash(job)
    r = subprocess.run([sys.executable, "-m", "mortise.learn.rerun", str(job)], capture_output=True, text=True, timeout=120)
    assert r.returncode == 2
    assert _tree_hash(job) == before


# ---------------------------------------------------------------- 審查 F1：刪除或撤回之後，學習資料夾裡不能留下複本


def _hits(folder: Path, needles: list[str]) -> list[str]:
    """整個資料夾裡（檔名與內容）找得到任何一個字串的檔。"""
    out = []
    for p in folder.rglob("*"):
        if any(n in p.name for n in needles):
            out.append(str(p.relative_to(folder)))
        elif p.is_file() and any(n.encode() in p.read_bytes() for n in needles):
            out.append(str(p.relative_to(folder)))
    return out


def _doc_id(job: Path) -> str:
    return json.loads((job / "artifacts" / "s1" / "source_doc.json").read_text(encoding="utf-8"))["doc_id"]


def test_forget_job_removes_rerun_copies_in_the_learn_folder(job, monkeypatch):
    """規格 3.6：複本放在 runs/<夜間 id>/rerun/<雜湊>/。刪除工作（ledger.forget_job）之後，
    整個學習資料夾搜尋工作 id 與 doc_id 前 16 碼要零筆（規格 3.5、4.2 第 10 步）——複本裡有原檔與 doc_id。"""
    from mortise.learn import ledger, paths

    monkeypatch.setattr(RR.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1, "", ""))
    other = job.parent / "20261207-0f0f0f0f0f0f"  # 另一份工作的複本不能被誤刪
    import shutil

    shutil.copytree(job, other)
    a = RR.rerun(job, out_root=paths.runs_dir() / "n1" / "rerun", pins={})
    b = RR.rerun(job, out_root=paths.runs_dir() / "n2" / "rerun", pins={"s5.bold": {}})
    c = RR.rerun(other, out_root=paths.runs_dir() / "n1" / "rerun", pins={})
    assert a.dir.is_dir() and b.dir.is_dir() and c.dir.is_dir()
    needles = [job.name, _doc_id(job)[:16]]
    assert _hits(paths.root(), needles)  # 複本裡確實有 doc_id（不然這個測試量不到東西）
    ledger.forget_job(job.name, _doc_id(job))
    assert not a.dir.exists() and not b.dir.exists()
    assert c.dir.is_dir()  # 別的工作的複本留著
    shutil.rmtree(c.dir)  # 另一份工作是同一份檔案（doc_id 相同）：拿掉它再搜
    assert _hits(paths.root(), needles) == []


def test_rerun_drops_the_copy_when_the_job_dies_while_running(job, tmp_path, monkeypatch):
    """子程序跑到一半，工作被刪除（寫了墓碑）或撤回：跑完不回 ok，複本刪掉。"""
    from mortise.learn import paths

    def die_meanwhile(cmd, **k):
        tombstones.add(job.name, None, "delete")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(RR.subprocess, "run", die_meanwhile)
    out = paths.runs_dir() / "n1" / "rerun"
    res = RR.rerun(job, out_root=out, pins={})
    assert not res.ok and res.reason == "tombstone" and res.dir is None
    assert not out.exists() or list(out.iterdir()) == []


def test_rerun_drops_the_copy_when_the_job_dies_during_a_timeout(job, monkeypatch):
    from mortise.learn import paths

    def die_then_timeout(cmd, timeout=None, **k):
        tombstones.add(job.name, None, "withdraw")
        raise subprocess.TimeoutExpired(cmd, timeout)

    monkeypatch.setattr(RR.subprocess, "run", die_then_timeout)
    out = paths.runs_dir() / "n1" / "rerun"
    res = RR.rerun(job, out_root=out, pins={}, timeout_s=1)
    assert not res.ok and res.reason == "tombstone" and res.dir is None
    assert not out.exists() or list(out.iterdir()) == []


def test_copy_carries_only_a_salted_marker(job, tmp_path, monkeypatch):
    """複本裡標記「這是哪份工作的複本」只用加鹽的雜湊（刪除時找得到；檔名與內容都沒有工作 id）。"""
    from mortise.learn import paths

    monkeypatch.setattr(RR.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1, "", ""))
    res = RR.rerun(job, out_root=tmp_path / "out", pins={})
    marker = json.loads((res.dir / RR.MARKER).read_text(encoding="utf-8"))
    assert marker == {"job_hash": paths.salted(job.name)}
    assert _hits(res.dir, [job.name]) == []
