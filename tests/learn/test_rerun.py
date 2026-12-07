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
