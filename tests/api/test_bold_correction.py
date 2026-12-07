"""粗體、斜體修正走 API（驗收第 8 項的 API 那一半）與修正單的來源斷言（驗收第 9 項的 JobManager 那一半）。

- 學習資料夾放一個假的 s5.bold 模型（只看筆畫粗細比、只對截圖），換上（live）；上傳的工作把它釘進 job.json，
  狀態的 learned_models 列出它。
- 用 API 對一個文字框送「粗體」、對另一段送「不是粗體＋斜體」：每個字段都照改、追蹤記 by="user"；
  指向表格儲存格的照樣收下但⑤略過（整張表不變）。模型說是粗體、使用者說不是的字段，輸出照使用者。
- 暫存複本重跑（rerun，釘著同一個模型）：使用者的修正照樣贏。
- ②到⑤不是使用者送的修正單：API（source 不是 user）回 422；JobManager.add_corrections 丟 ValueError、什麼都不記。
輸入是 tests/fixtures/doc_a4.pdf 渲染後加上截圖的劣化（虛構文件）。
"""

from __future__ import annotations

import hashlib
import importlib
import json
import os
import time
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from mortise.artifacts import CorrectionSource, ElementList, Layout, Provenance, StyledDoc
from mortise.decide import model as M
from mortise.decide import slots as S
from mortise.decide import trace as T
from mortise.eval import synth as SY
from mortise.eval.truth import render_truth
from mortise.learn import active, paths
from mortise.pipeline.runner import user_correction
from mortise.pipeline.store import Store

FIX = Path(__file__).parents[1] / "fixtures"
CANARY = "c0ffee00canary"


def _seal(pack: dict) -> dict:
    body = {k: v for k, v in pack.items() if k not in ("id", "sha256")}
    sha = M.pack_sha256(body)
    return {**body, "sha256": sha, "id": M.model_id(body["slot"], sha)}


def stroke_pack(upstream: dict) -> dict:
    """只看筆畫粗細比的 s5.bold 模型：p(粗體) = sigmoid(100 ×（筆畫粗細比 − 0.05））（與 tests/decide 的假模型相同）。"""
    cols = list(S.columns("s5.bold"))
    n = len(cols)
    coef = [0.0] * n
    coef[cols.index("stroke_ratio")] = 100.0
    return _seal({
        "format": M.FORMAT, "slot": "s5.bold", "schema": S.SLOTS["s5.bold"].schema, "kind": "binary", "group": "screenshot",
        "features": cols, "ranges": {"lo": [-1e6] * n, "hi": [1e6] * n, "margin": 0.1}, "algo": "logreg",
        "logreg": {"mean": [0.0] * n, "scale": [1.0] * n, "coef": coef, "intercept": -5.0}, "gbdt": None,
        "calibration": {"type": "none"}, "tau": 0.5, "upstream": upstream,
        "trained": {"at": "2026-12-07T03:12:45Z", "backend": "numpy-logreg/1", "seed": 7, "rows": 300, "docs": 12},
    })


@pytest.fixture(scope="module")
def learn_dir(tmp_path_factory):
    return tmp_path_factory.mktemp("learn-bold")


@pytest.fixture(autouse=True)
def _learn_sandbox(learn_dir, monkeypatch):
    """這個檔的測試共用同一個學習資料夾（換上的假模型、擁有者權杖要跨測試）。"""
    monkeypatch.setenv(paths.ENV, str(learn_dir))
    monkeypatch.delenv("MORTISE_MODELS", raising=False)


@pytest.fixture(scope="module")
def served(learn_dir, tmp_path_factory):
    saved = {k: os.environ.get(k) for k in (paths.ENV, "MORTISE_JOBS", "MORTISE_MODELS")}
    os.environ[paths.ENV] = str(learn_dir)
    os.environ["MORTISE_JOBS"] = str(tmp_path_factory.mktemp("jobs"))
    os.environ.pop("MORTISE_MODELS", None)
    try:
        import mortise.api.app as appmod

        importlib.reload(appmod)
        active.clear_caches()
        # 假模型：上游照這台機器現在的狀態寫（不然會被當成過期），金絲雀指紋也先寫好
        up = active.current_upstream(appmod.CFG)
        cf = paths.canary_file(up["engine"], str(up["machine"]))
        cf.parent.mkdir(parents=True, exist_ok=True)
        cf.write_text(json.dumps({"fingerprint": CANARY}), encoding="utf-8")
        pack = stroke_pack({**{k: up[k] for k in ("stages", "cfg", "ocr", "uv", "fonts")}, "canary": CANARY, "code": "test"})
        d = paths.model_dir("s5.bold", pack["id"])
        d.mkdir(parents=True, exist_ok=True)
        (d / "model.json").write_text(json.dumps(pack, sort_keys=True), encoding="utf-8")
        active.write_active({"format": M.ACTIVE_FORMAT, "updated": "2026-12-07T03:41:00Z", "settings": {}, "calibration": {},
                             "slots": {"s5.bold": {"screenshot": {"model": pack["id"], "sha256": pack["sha256"], "tau": 0.5,
                                                                   "state": "live", "since": "2026-12-07T03:41:00Z", "previous": None}}}})
        active.clear_caches()
        pins = active.current_pins()
        assert pins["s5.bold"]["screenshot"]["model"] == pack["id"]
        assert active.models_for_job(pins, cfg=appmod.CFG), active.pin_status(pins, cfg=appmod.CFG)
        # 截圖：虛構的 A4 文件渲染後加上截圖的劣化
        img = render_truth(FIX / "doc_a4.pdf", 0, 150.0)[0]
        deg, _, _ = SY.degrade(np.ascontiguousarray(img), "screenshot", 13)
        src = tmp_path_factory.mktemp("inputs") / "screenshot.png"
        Image.fromarray(deg).save(src, compress_level=1)
        c = TestClient(appmod.app, client=("127.0.0.1", 50000), base_url="http://127.0.0.1:8000")
        assert c.get("/api/learn/status").json()["owner"] is True
        with src.open("rb") as f:
            r = c.post("/api/jobs", files={"file": ("screenshot.png", f, "image/png")}, data={"outputs": "pdf"})
        assert r.status_code == 201, r.text
        job = r.json()["job_id"]
        assert _wait(c, job)["status"] == "done"
        yield {"app": appmod, "client": c, "job": job, "dir": appmod.JOBS.root / job, "pack": pack}
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        active.clear_caches()


def _wait(c: TestClient, job: str, timeout: float = 300) -> dict:
    t0 = time.time()
    while time.time() - t0 < timeout:
        st = c.get(f"/api/jobs/{job}").json()
        if st["status"] in ("done", "failed"):
            return st
        time.sleep(0.4)
    raise AssertionError("工作逾時")


def _decisions(job_dir: Path) -> tuple[dict, dict[tuple[str, str], dict]]:
    head, rows = T.read(job_dir, "styled")
    assert head is not None
    return head, {(r["slot"], r["unit"]): r for r in rows if r["type"] == "decision"}


def _units_in(job_dir: Path, paragraph_ids: set[str]) -> set[str]:
    st = Store(job_dir)
    layout = st.load("s4/layout", Layout)
    lines = {t.id: t for t in st.load("s3/page-001", ElementList).texts}
    return {f"{lid}#{j}" for p in layout.pages[0].paragraphs if p.id in paragraph_ids for lid in p.line_ids
            for j, r in enumerate(lines[lid].runs) if r.text.strip() and r.font_size.source != Provenance.EXACT}


def _tree_hash(d: Path) -> str:
    h = hashlib.sha256()
    for f in sorted(p for p in d.rglob("*") if p.is_file()):
        h.update(str(f.relative_to(d)).encode())
        h.update(f.read_bytes())
    return h.hexdigest()


@pytest.fixture(scope="module")
def corrected(served):
    """API：文字框設粗體、另一段設不是粗體＋斜體，另外兩張指向表格儲存格（要被略過）。"""
    c, job = served["client"], served["job"]
    before = Store(served["dir"]).load("s5/styled_doc", StyledDoc)
    el = c.get(f"/api/jobs/{job}/pages/1/elements").json()
    boxes = [b for b in el["text_boxes"] if b["paragraphs"]]
    assert len(boxes) >= 2 and el["tables"], "測試文件要有兩個以上的文字框與一張表"
    box, para = boxes[0], boxes[1]["paragraphs"][0]
    cell = next(x for x in el["tables"][0]["cells"] if x["paragraphs"])
    body = [
        {"field": "bold", "value": True, "element_id": box["id"], "page": 1},
        {"field": "bold", "value": False, "element_id": para["id"], "page": 1},
        {"field": "italic", "value": True, "element_id": para["id"], "page": 1},
        {"field": "bold", "value": True, "element_id": cell["id"], "page": 1},
        {"field": "italic", "value": True, "element_id": cell["id"], "page": 1},
    ]
    r = c.post(f"/api/jobs/{job}/corrections", json=body)
    assert r.status_code == 202, r.text
    st = _wait(c, job)
    assert st["status"] == "done" and st["corrections"] == 5
    return {"box": box, "para": para, "before": before}


def test_model_is_pinned_and_listed(served):
    st = served["client"].get(f"/api/jobs/{served['job']}").json()
    assert st["learned_models"] == [{"slot": "s5.bold", "group": "screenshot", "model": served["pack"]["id"]}]
    j = json.loads((served["dir"] / "job.json").read_text(encoding="utf-8"))
    assert j["models"]["s5.bold"]["screenshot"]["model"] == served["pack"]["id"]
    head, dec = _decisions(served["dir"])
    assert head["models"] != "" and any(r["by"] == "model" for (s, _), r in dec.items() if s == "s5.bold")


def test_bold_italic_via_api_every_run_and_trace(served, corrected):
    job_dir = served["dir"]
    styled = Store(job_dir).load("s5/styled_doc", StyledDoc)
    page = styled.pages[0]
    box = next(tb for tb in page.text_boxes if tb.id == corrected["box"]["id"])
    para = next(sp for tb in page.text_boxes for sp in tb.paragraphs if sp.id == corrected["para"]["id"])
    assert box.paragraphs and all(r.bold for sp in box.paragraphs for r in sp.runs)
    assert para.runs and all(not r.bold and r.italic for r in para.runs)
    _, dec = _decisions(job_dir)
    box_units = _units_in(job_dir, {sp.id for sp in box.paragraphs})
    para_units = _units_in(job_dir, {para.id})
    assert box_units and para_units
    for u in box_units:
        r = dec[("s5.bold", u)]
        assert r["by"] == "user" and r["candidates"][r["final"]] == "true"
    for u in para_units:
        r = dec[("s5.bold", u)]
        assert r["by"] == "user" and r["candidates"][r["final"]] == "false"
    others = [r for (s, u), r in dec.items() if s == "s5.bold" and u not in box_units | para_units]
    assert others and any(r["by"] == "model" for r in others)  # 模型仍在其他地方作用
    # 模型說是粗體、使用者說不是：輸出照使用者
    assert any(r["model"] and r["model"]["choice"] == 1 for u in para_units for r in [dec[("s5.bold", u)]])


def test_table_cell_corrections_are_accepted_but_skipped(served, corrected):
    after = Store(served["dir"]).load("s5/styled_doc", StyledDoc)
    assert after.pages[0].tables == corrected["before"].pages[0].tables


@pytest.mark.parametrize("value", ["true", 1, 0, None, "yes", [True]])
def test_bold_value_must_be_boolean(served, value):
    c, job = served["client"], served["job"]
    n = c.get(f"/api/jobs/{job}").json()["corrections"]
    for field in ("bold", "italic"):
        r = c.post(f"/api/jobs/{job}/corrections", json=[{"field": field, "value": value, "element_id": "p001-tb-0", "page": 1}])
        assert r.status_code == 422 and "bold／italic 的值要是 true 或 false" in r.text
    assert c.get(f"/api/jobs/{job}").json()["corrections"] == n


def test_api_rejects_non_user_source(served):
    c, job = served["client"], served["job"]
    n = c.get(f"/api/jobs/{job}").json()["corrections"]
    for src in ("ai", "verify", "claude"):
        r = c.post(f"/api/jobs/{job}/corrections", json=[{"field": "bold", "value": True, "element_id": "p001-tb-0", "page": 1, "source": src}])
        assert r.status_code == 422, src
    assert c.get(f"/api/jobs/{job}").json()["corrections"] == n


@pytest.mark.parametrize("stage,field,value", [(2, "size", {"width": 210, "height": 297, "unit": "mm"}), (3, "text", "虛構"),
                                               (4, "role", "title"), (5, "bold", True)])
@pytest.mark.parametrize("source", [CorrectionSource.AI, CorrectionSource.VERIFY])
def test_job_manager_rejects_non_user_corrections(served, stage, field, value, source):
    jobs, job, job_dir = served["app"].JOBS, served["job"], served["dir"]
    before_state = (job_dir / "job.json").read_bytes()
    snaps = job_dir / "feedback" / "corrections.jsonl"
    before_snaps = snaps.read_bytes() if snaps.exists() else b""
    good = user_correction(5, "italic", True, element_id="p001-tb-0", page_index=0, n=900)
    bad = user_correction(stage, field, value, element_id="p001-tb-0", page_index=0, n=901).model_copy(update={"source": source})
    with pytest.raises(ValueError):
        jobs.add_corrections(job, [good, bad])  # 有一張不是使用者的：整批都不收
    assert (job_dir / "job.json").read_bytes() == before_state
    assert (snaps.read_bytes() if snaps.exists() else b"") == before_snaps
    assert served["client"].get(f"/api/jobs/{job}").json()["status"] == "done"  # 沒有排進去重跑


def test_rerun_with_pinned_model_keeps_user_correction(served, corrected, tmp_path):
    from mortise.learn.rerun import rerun

    job_dir = served["dir"]
    before = _tree_hash(job_dir)
    res = rerun(job_dir, out_root=tmp_path / "reruns", ai="off", timeout_s=600)
    assert res.ok, res.reason
    assert _tree_hash(job_dir) == before  # 原工作資料夾一個位元都沒動
    styled = Store(res.dir).load("s5/styled_doc", StyledDoc)
    page = styled.pages[0]
    box = next(tb for tb in page.text_boxes if tb.id == corrected["box"]["id"])
    para = next(sp for tb in page.text_boxes for sp in tb.paragraphs if sp.id == corrected["para"]["id"])
    assert all(r.bold for sp in box.paragraphs for r in sp.runs)
    assert all(not r.bold and r.italic for r in para.runs)
    head, dec = _decisions(res.dir)
    assert head["models"] != ""
    # 與原工作的⑤完全相同（同一組模型、同一批修正）
    orig = Store(job_dir).load("s5/styled_doc", StyledDoc)
    assert styled.model_dump(mode="json") == orig.model_dump(mode="json")
    # 不用模型（pins={}）重跑：使用者的修正仍然在
    plain = rerun(job_dir, out_root=tmp_path / "reruns", pins={}, ai="off", timeout_s=600)
    assert plain.ok and plain.dir != res.dir
    head2, dec2 = _decisions(plain.dir)
    assert head2["models"] == "" and all(r["by"] in ("rule", "user") for r in dec2.values())
    p2 = Store(plain.dir).load("s5/styled_doc", StyledDoc).pages[0]
    assert all(not r.bold and r.italic for tb in p2.text_boxes for sp in tb.paragraphs if sp.id == corrected["para"]["id"] for r in sp.runs)
