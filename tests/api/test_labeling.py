"""快速檢查（api/labeling.py）：
挑題（最沒把握的＋依信心區間分層隨機抽、抽到的機率）、不重複出題、回答的格式（系統值與信心值快照）、批次重送不重複、復原、
套用後鎖定（重跑後字還在）、沒同意的工作不進回饋資料庫、同意的工作進去而且整批換新；
回答轉成回饋格式後 FeedbackStore、校準（分層加權）、ocr_dataset（確認的行是正樣本）讀得懂；模擬標註 60 題。
用 tests/fixtures 的虛構文件：掃描件是用 synth.degrade 合成的（有真值）。"""

from __future__ import annotations

import difflib
import importlib
import io
import json
import os
import re
import time
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

FX = Path(__file__).parents[1] / "fixtures"
SCAN_SRC = FX / "borderless_tables.pdf"  # 合成掃描用的虛構表格頁
ROLE_SRC = FX / "two_column_notes.pdf"  # 原生 PDF：只有角色題


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    from fastapi.testclient import TestClient

    saved = {k: os.environ.get(k) for k in ("MORTISE_JOBS", "MORTISE_FEEDBACK", "MORTISE_OFFLINE")}
    os.environ["MORTISE_JOBS"] = str(tmp_path_factory.mktemp("jobs"))
    os.environ.pop("MORTISE_FEEDBACK", None)  # 用預設：工作目錄/_feedback
    os.environ["MORTISE_OFFLINE"] = "1"
    import mortise.api.app as appmod

    importlib.reload(appmod)
    yield TestClient(appmod.app)
    for k, v in saved.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v


def _wait(client, job_id, timeout=600):
    t0 = time.time()
    while time.time() - t0 < timeout:
        st = client.get(f"/api/jobs/{job_id}").json()
        if st["status"] in ("done", "failed"):
            return st
        time.sleep(0.3)
    raise AssertionError("工作逾時")


def _scan_image() -> tuple[bytes, list[str]]:
    """虛構表格頁 → 90 dpi 合成掃描（強度 2：信心值有高有低）。回傳（JPEG、真值的每一行字）。"""
    from mortise.eval import synth

    img, segs = synth.render_pdf_page(SCAN_SRC, 0, dpi=90)
    deg, _, _ = synth.degrade(img, "scan", seed=9, strength=2.0)
    buf = io.BytesIO()
    Image.fromarray(np.ascontiguousarray(deg)).save(buf, "JPEG", quality=88)
    return buf.getvalue(), [s["text"] for s in segs]


def _upload(client, name: str, data: bytes, mime: str, consent: bool) -> str:
    r = client.post("/api/jobs", files={"file": (name, data, mime)}, data={"outputs": "pdf", "allow_training": "true" if consent else "false"})
    assert r.status_code == 201, r.text
    job_id = r.json()["job_id"]
    assert _wait(client, job_id)["status"] == "done"
    return job_id


@pytest.fixture(scope="module")
def scan(client):
    data, truth = _scan_image()
    return _upload(client, "scan.jpg", data, "image/jpeg", consent=False), truth


@pytest.fixture(scope="module")
def roles_job(client):
    return _upload(client, ROLE_SRC.name, ROLE_SRC.read_bytes(), "application/pdf", consent=True)


def _pipe(job_id: str):
    import mortise.api.app as appmod

    return appmod.JOBS.pipeline(job_id)


def _labels(job_id: str) -> dict:
    from mortise.eval.feedback import job_labels

    return job_labels(_pipe(job_id).dir)


_N = [0]


def _aid() -> str:
    _N[0] += 1
    return f"t{_N[0]:05d}"


# ====================================================================== 挑題（不跑流水線）


def _fake(n_text: int = 200, n_role: int = 30, seed: int = 0):
    from mortise.api import labeling as L

    rng = np.random.default_rng(seed)
    out = []
    for i in range(n_text):
        conf = float(min(1.0, rng.beta(6, 1.2)))
        out.append(L.Cand(L.question_id("text", 0, f"p001-t-{i:08x}", "text"), "text_line", "text", 0, f"p001-t-{i:08x}", "text", 3, f"字{i}", conf, (0, 0, 1, 0.1)))
    for i in range(n_role):
        conf = float(rng.uniform(0.4, 0.95))
        out.append(L.Cand(L.question_id("role", 0, f"p001-p-{i:08x}", "role"), "role", "role", 0, f"p001-p-{i:08x}", "role", 4, "body", conf, (0, 0, 1, 0.2)))
    for c in out:
        c.u = L._u01("job", c.id)
        c.stratum = L._stratum(c.group, c.confidence, L.DEFAULT_PARAMS["strata_cuts"])
    return out


def test_stratum_edges():
    from mortise.api.labeling import _stratum

    cuts = [0.5, 0.7, 0.85, 0.95]
    assert _stratum("text", 0.0, cuts) == "text:0.00-0.50"
    assert _stratum("text", 0.5, cuts) == "text:0.50-0.70"
    assert _stratum("text", 0.9499, cuts) == "text:0.85-0.95"
    assert _stratum("text", 0.95, cuts) == "text:0.95-1.00"
    assert _stratum("text", 1.0, cuts) == "text:0.95-1.00"


def test_select_mix_order_and_probability():
    """20 題：6 題分層隨機（文字 5、角色 1）、14 題最沒把握的（信心值由低到高、角色題最多 2 題）；兩種交錯；抽到的機率 =（位置 + 1）÷ 層的大小。"""
    from mortise.api import labeling as L

    cands = _fake()
    picks = L.select(cands, {"answers": []}, 20, dict(L.DEFAULT_PARAMS))
    assert len(picks) == 20 and len({c.id for c, _ in picks}) == 20
    rand = [(c, s) for c, s in picks if s["method"] == "stratified"]
    unc = [(c, s) for c, s in picks if s["method"] == "uncertain"]
    assert len(rand) == 6 and len(unc) == 14
    assert sum(c.group == "text" for c, _ in rand) == 5 and sum(c.group == "role" for c, _ in rand) == 1
    assert sum(c.group == "role" for c, _ in unc) <= max(1, int(14 * 0.15))
    # 最沒把握的：信心值由低到高；沒被挑到的文字題信心值都不比挑到的低（分層抽走的除外）
    confs = [c.confidence for c, _ in unc]
    assert confs == sorted(confs)
    picked = {c.id for c, _ in picks}
    worst_text = max(c.confidence for c, _ in unc if c.group == "text")
    assert all(c.confidence >= worst_text for c in cands if c.group == "text" and c.id not in picked)
    assert all(s["inclusion_probability"] == 1.0 for _, s in unc)
    # 分層：每層依固定的隨機數排序，抽到第 k 個的機率是 (k + 1) / 層的大小
    for c, s in rand:
        members = sorted((x for x in cands if x.stratum == c.stratum), key=lambda x: (x.u, x.id))
        k = [x.id for x in members].index(c.id)
        assert s["stratum"] == c.stratum and s["stratum_size"] == len(members) and s["stratum_rank"] == k
        assert s["inclusion_probability"] == pytest.approx((k + 1) / len(members), abs=1e-6)
    # 交錯：前半與後半都有分層隨機的題目（中途停下也兩種都有）
    pos = [i for i, (_, s) in enumerate(picks) if s["method"] == "stratified"]
    assert min(pos) < 10 <= max(pos)
    # 同一份資料每次挑的題目一樣（隨機數由工作編號與題目編號算出）
    assert [c.id for c, _ in L.select(cands, {"answers": []}, 20, dict(L.DEFAULT_PARAMS))] == [c.id for c, _ in picks]


def test_select_never_reserves_and_balances_strata():
    """答過的（含跳過）不再出；連續答 5 輪，各信心區間分層抽到的題數最多差 1（只比還有題目的層：低信心的層常被「最沒把握的」先抽光）；
    跳過的不算進層的大小。"""
    from mortise.api import labeling as L

    cands = _fake(seed=1)
    labels: dict = {"answers": []}
    seen: set[str] = set()
    for rnd in range(5):
        picks = L.select(cands, labels, 20, dict(L.DEFAULT_PARAMS))
        ids = [c.id for c, _ in picks]
        assert not (set(ids) & seen)
        seen |= set(ids)
        for i, (c, s) in enumerate(picks):
            ans = "skip" if (rnd == 0 and i == 0) else "right"
            labels["answers"].append({"answer_id": f"a{rnd}-{i}", "question_id": c.id, "answer": ans, "question": {"sampling": s}})
    have: dict[str, int] = {}
    for a in labels["answers"]:
        s = a["question"]["sampling"]
        if s["method"] == "stratified" and a["answer"] != "skip":
            have[s["stratum"]] = have.get(s["stratum"], 0) + 1
    sizes = {}
    for c in cands:
        sizes[c.stratum] = sizes.get(c.stratum, 0) + 1
    text = {h: n for h, n in have.items() if h.startswith("text:")}
    answered = {a["question_id"] for a in labels["answers"]}
    full = [h for h in sizes if h.startswith("text:") and any(c.stratum == h and c.id not in answered for c in cands)]  # 還有題目的層
    assert len(text) >= 3 and max(text[h] for h in full) - min(text.get(h, 0) for h in full) <= 1
    skipped_id = labels["answers"][0]["question_id"]
    skipped = next(c for c in cands if c.id == skipped_id)
    later = L.select(cands, labels, 20, dict(L.DEFAULT_PARAMS))
    assert skipped_id not in [c.id for c, _ in later]
    assert all(s["stratum_size"] == sizes[s["stratum"]] - (1 if s["stratum"] == skipped.stratum else 0) for _, s in later if s["method"] == "stratified")


# ====================================================================== 回饋格式與校準（不跑流水線）


def _q(i: int, conf: float, method: str, pi: float, field: str = "text", value: str = "abc") -> dict:
    return {"id": f"q-{i:012x}", "kind": "text_line" if field == "text" else "role", "page": 1, "page_index": 0, "element_id": f"p001-t-{i:08x}",
            "field": field, "target_stage": 3 if field == "text" else 4, "system_value": value, "confidence": conf,
            "sampling": {"method": method, "stratum": "text:0.85-0.95", "stratum_size": 10, "stratum_rank": 0, "inclusion_probability": pi}}


def test_labels_feedback_format_and_annotations(tmp_path):
    """對 → 確認（附快照與抽題方式）；錯 → 標錯（correct = false、③ text）；打了字 → 另一張使用者修正單；跳過 → 沒有資料。
    轉成標註資料時「錯＋打了字」只算一筆（修正），不重複；舊格式的確認與標錯不多出新欄位。"""
    from mortise.eval.feedback import (Confirmation, Feedback, FeedbackStore, FlaggedIssue, labels_feedback_items, load_feedback, parse_feedback)

    labels = {"answers": [
        {"answer_id": "a1", "question_id": "q-000000000001", "answer": "right", "value": None, "question": _q(1, 0.91, "stratified", 0.25)},
        {"answer_id": "a2", "question_id": "q-000000000002", "answer": "wrong", "value": None, "question": _q(2, 0.42, "uncertain", 1.0)},
        {"answer_id": "a3", "question_id": "q-000000000003", "answer": "wrong", "value": "abd", "question": _q(3, 0.55, "uncertain", 1.0)},
        {"answer_id": "a4", "question_id": "q-000000000004", "answer": "skip", "value": None, "question": _q(4, 0.30, "uncertain", 1.0)},
    ]}
    it = labels_feedback_items(labels)
    assert len(it["confirmations"]) == 1 and len(it["issues"]) == 2 and len(it["corrections"]) == 1
    c = it["confirmations"][0]
    assert (c["target_stage"], c["field"], c["system_value"], c["system_confidence"]) == (3, "text", "abc", 0.91)
    assert c["sampling"]["method"] == "stratified" and c["sampling"]["inclusion_probability"] == 0.25 and c["sampling"]["source"] == "quick_label"
    assert all(i["correct"] is False and i["target_stage"] == 3 and i["field"] == "text" and i["tags"] == ["text_wrong"] for i in it["issues"])
    cor = it["corrections"][0]
    assert cor.id.startswith("lbl-") and cor.new_value == "abd" and cor.target_stage == 3 and cor.source.value == "user"
    assert it["snapshots"][cor.id] == {"system_value": "abc", "system_confidence": 0.55}
    fb = Feedback(sample="s.jpg", corrections=it["corrections"], snapshots=it["snapshots"], confirmations=[Confirmation(**x) for x in it["confirmations"]],
                  issues=[FlaggedIssue(**x) for x in it["issues"]])
    st = FeedbackStore(tmp_path / "store")
    p = st.add(fb)
    back = load_feedback(p)
    assert back.confirmations[0].sampling["inclusion_probability"] == 0.25 and back.issues[0].target_stage == 3
    rows = st.to_annotations()
    assert len(rows) == 3
    by = {r["element_id"]: r for r in rows}
    assert by["p001-t-00000001"]["corrected"] is False and by["p001-t-00000001"]["sampling"]["method"] == "stratified"
    assert by["p001-t-00000002"]["kind"] == "flag" and by["p001-t-00000002"]["corrected"] is True and by["p001-t-00000002"]["stage"] == 3
    assert by["p001-t-00000003"]["kind"] == "correction" and by["p001-t-00000003"]["system_confidence"] == 0.55
    assert by["p001-t-00000003"].get("flagged") is True and by["p001-t-00000003"]["sampling"]["method"] == "uncertain"
    # 已經套用的修正不再列（它在工作的修正單裡）
    assert labels_feedback_items(labels, it["corrections"])["corrections"] == []
    # 舊格式：沒有新欄位的確認與標錯，寫出來和以前一樣（不多出 sampling、target_stage、field）
    old = Feedback(sample="x", confirmations=[Confirmation(target_stage=4, field="element", element_id="e1", page_index=0)],
                   issues=[FlaggedIssue(page_index=0, element_id="e1", tags=["other"], correct=False)]).to_dict()
    assert "sampling" not in old["confirmations"][0]
    assert not ({"target_stage", "field", "sampling"} & set(old["issues"][0]))
    assert parse_feedback(old).issues[0].target_stage is None


def test_calibration_from_labels_uses_only_stratified_with_weights():
    """分層校準只用隨機抽到的題目、權重 1 ÷ 抽到的機率；mode="all" 與 calibration_from_annotations 相同。"""
    from mortise.eval.feedback import calibration_from_annotations, calibration_from_labels, labeling_summary

    rows = []
    # 0.9 那一箱：隨機抽的 6 筆對（機率 0.5，權重 2）、2 筆錯（機率 1，權重 1）→ 加權可靠度 12/14
    for k in range(8):
        rows.append({"stage": 3, "field": "text", "system_confidence": 0.92, "corrected": k >= 6,
                     "sampling": {"method": "stratified", "inclusion_probability": 0.5 if k < 6 else 1.0}})
    # 0.3 那一箱：隨機抽的 3 對 3 錯（權重 1）
    for k in range(6):
        rows.append({"stage": 3, "field": "text", "system_confidence": 0.31, "corrected": k >= 3, "sampling": {"method": "stratified", "inclusion_probability": 1.0}})
    # 最沒把握的（不能直接拿來算可靠度）：全部錯
    for k in range(20):
        rows.append({"stage": 3, "field": "text", "system_confidence": 0.33, "corrected": True, "sampling": {"method": "uncertain", "inclusion_probability": 1.0}})
    params = {"calib_min_total": 10, "calib_min_per_bin": 5, "calib_min_bins": 2, "calib_min_each": 3}
    tab = calibration_from_labels(rows, 3, "text", params)
    assert tab.sufficient and tab.n_total == 14 and tab.scope.endswith(":stratified")
    b9 = next(b for b in tab.bins if b.lo <= 0.92 < b.hi)
    b3 = next(b for b in tab.bins if b.lo <= 0.31 < b.hi)
    assert b9.accuracy == pytest.approx(12 / 14) and b3.accuracy == pytest.approx(0.5)
    allt = calibration_from_labels(rows, 3, "text", params, mode="all")
    assert allt.to_dict() == calibration_from_annotations(rows, 3, "text", params).to_dict()
    assert next(b for b in allt.bins if b.lo <= 0.31 < b.hi).accuracy < 0.5  # 混進最沒把握的：低信心那一箱看起來更差（偏差）
    s = labeling_summary(rows, 3, "text", {"calib_min_total": 50, "calib_min_each": 5})
    assert s["rows"] == 34 and s["by_method"] == {"stratified": 14, "uncertain": 20} and s["more_total"] == 16
    assert s["stratified_weight_sum"] == pytest.approx(6 * 2 + 2 + 6)


# ====================================================================== API（合成掃描工作）


def test_queue_questions_and_crops(client, scan):
    """題目的欄位、比例與排序；裁切圖是 JPEG、寬度不超過上限；挑題的時間。"""
    from mortise.api import labeling as L

    job_id, _ = scan
    r = client.get(f"/api/jobs/{job_id}/label-queue?limit=20")
    assert r.status_code == 200, r.text
    body = r.json()
    qs = body["questions"]
    assert len(qs) == 20 and body["candidates"] >= 40 and body["open"] == body["candidates"]
    assert body["policy"]["random_share"] == 0.3 and body["elapsed_ms"] < 5000
    assert {q["kind"] for q in qs} <= {"text_line", "table_cell", "role"} and any(q["field"] == "text" for q in qs)
    for q in qs:
        assert q["image"].startswith(f"/api/jobs/{job_id}/pages/{q['page']}/crop?box=")
        assert q["reason"]["code"] in ("low_confidence", "random_check") and 0 <= q["confidence"] <= 1
        assert q["system_value"] and q["element_id"] and q["sampling"]["method"] in ("stratified", "uncertain")
        assert (q["choices"] is not None) == (q["field"] == "role")
    assert sum(q["sampling"]["method"] == "stratified" for q in qs) == 6
    unc = [q["confidence"] for q in qs if q["sampling"]["method"] == "uncertain" and q["field"] == "text"]
    assert unc == sorted(unc)
    cands = L.candidates(_pipe(job_id), job_id, dict(L.DEFAULT_PARAMS))
    picked = {q["id"] for q in qs}
    assert all(c.confidence >= max(unc) for c in cands if c.group == "text" and c.id not in picked)
    img = client.get(qs[0]["image"])
    assert img.status_code == 200 and img.headers["content-type"] == "image/jpeg"
    w, h = (int(v) for v in img.headers["X-Mortise-Crop"].split("x"))
    assert w <= 720 and Image.open(io.BytesIO(img.content)).size == (w, h)
    assert client.get(qs[0]["image"], headers={"If-None-Match": img.headers["ETag"]}).status_code == 304
    big = client.get(qs[0]["image"].split("&width=")[0] + "&width=4000")
    assert int(big.headers["X-Mortise-Crop"].split("x")[0]) <= 1600
    assert client.get(f"/api/jobs/{job_id}/pages/1/crop?box=0.5,0.5,0.2,0.9").status_code == 422
    assert client.get(f"/api/jobs/{job_id}/pages/9/crop?box=0,0,1,1").status_code == 409


def test_answer_batch_resend_undo_and_no_reserve(client, scan, tmp_path):
    """一次送 6 筆（3 對、2 錯其中 1 筆打了字、1 跳過）；整批重送不重複；復原最後一題；下一批不出答過的題目。"""
    from mortise.eval.feedback import labels_feedback_items

    job_id, _ = scan
    qs = client.get(f"/api/jobs/{job_id}/label-queue?limit=20").json()["questions"]
    text = [q for q in qs if q["field"] == "text"]
    fixed_value = text[3]["system_value"] + "X"
    batch = [{"answer_id": _aid(), "question_id": text[0]["id"], "answer": "right"},
             {"answer_id": _aid(), "question_id": text[1]["id"], "answer": "right"},
             {"answer_id": _aid(), "question_id": text[2]["id"], "answer": "wrong"},
             {"answer_id": _aid(), "question_id": text[3]["id"], "answer": "wrong", "value": fixed_value},
             {"answer_id": _aid(), "question_id": text[4]["id"], "answer": "skip"},
             {"answer_id": _aid(), "question_id": text[5]["id"], "answer": "right"}]
    r = client.post(f"/api/jobs/{job_id}/labels", json={"answers": batch})
    assert r.status_code == 200, r.text
    assert [x["status"] for x in r.json()["results"]] == ["saved"] * 6
    r2 = client.post(f"/api/jobs/{job_id}/labels", json={"answers": batch})  # 網路斷掉重送
    assert [x["status"] for x in r2.json()["results"]] == ["duplicate"] * 6
    assert len(_labels(job_id)["answers"]) == 6
    s = r2.json()["summary"]
    assert (s["answered"], s["right"], s["wrong"], s["fixed"], s["skipped"]) == (5, 3, 2, 1, 1)
    assert s["pending"] == [{"field": "text", "value": fixed_value, "element_id": text[3]["element_id"], "page": text[3]["page"]}]
    assert s["consented"] is False and s["calibration"]["rows"] >= 5 and s["calibration"]["more_answers"] > 0
    # 回答帶著出題當時的快照（系統值、信心值、抽題方式）
    it = labels_feedback_items(_labels(job_id))
    conf = {c["element_id"]: c for c in it["confirmations"]}
    assert conf[text[0]["element_id"]]["system_value"] == text[0]["system_value"]
    assert conf[text[0]["element_id"]]["system_confidence"] == pytest.approx(text[0]["confidence"])
    assert conf[text[0]["element_id"]]["sampling"]["method"] == text[0]["sampling"]["method"]
    assert {i["element_id"] for i in it["issues"]} == {text[2]["element_id"], text[3]["element_id"]}
    # 不認得的題目、角色題的錯誤答案
    bad = client.post(f"/api/jobs/{job_id}/labels", json={"answers": [{"answer_id": _aid(), "question_id": "q-ffffffffffff", "answer": "right"}]})
    assert bad.json()["results"][0]["status"] == "unknown_question"
    assert client.post(f"/api/jobs/{job_id}/labels", json={"answers": [{"answer_id": "../x", "question_id": text[0]["id"], "answer": "right"}]}).status_code == 422
    # 復原最後一題（第 6 筆）
    u = client.post(f"/api/jobs/{job_id}/labels/undo", json={})
    assert u.status_code == 200 and u.json()["undone"]["answer_id"] == batch[5]["answer_id"]
    assert u.json()["question"]["id"] == text[5]["id"] and "/crop?box=" in u.json()["question"]["image"]
    assert len(_labels(job_id)["answers"]) == 5
    # 下一批：答過的（含跳過）不再出；復原的那題可以再出
    nxt = client.get(f"/api/jobs/{job_id}/label-queue?limit=60").json()["questions"]
    ids = {q["id"] for q in nxt}
    assert not ({b["question_id"] for b in batch[:5]} & ids) and text[5]["id"] in ids
    # 同一題改答案 → replaced（不會有兩筆）
    rr = client.post(f"/api/jobs/{job_id}/labels", json={"answers": [{"answer_id": _aid(), "question_id": text[2]["id"], "answer": "right"}]})
    assert rr.json()["results"][0]["status"] == "replaced" and len(_labels(job_id)["answers"]) == 5


def test_no_consent_stays_in_job(client, scan):
    """沒勾同意：回答只在工作目錄（labels/labels.json），回饋資料庫裡沒有這份工作。"""
    import mortise.api.app as appmod

    job_id, _ = scan
    assert (_pipe(job_id).dir / "labels" / "labels.json").exists()
    samples = Path(appmod.JOBS.feedback_root) / "samples"
    assert not samples.exists() or not list(samples.glob(f"{job_id}__*"))


def test_apply_then_locked(client, scan):
    """套用修正：從③重跑、字換成使用者的字；套用後那一題鎖定（不能改答案、不能復原），也不再出題。"""
    from mortise.eval.runner import load_artifacts

    job_id, _ = scan
    s = client.get(f"/api/jobs/{job_id}/labels").json()
    assert len(s["pending"]) == 1
    pend = s["pending"][0]
    ans = next(a for a in _labels(job_id)["answers"] if a.get("value") == pend["value"])
    r = client.post(f"/api/jobs/{job_id}/labels/apply")
    assert r.status_code == 202 and r.json()["applied"] == 1
    assert _wait(client, job_id)["status"] == "done"
    run = load_artifacts(_pipe(job_id))
    assert any(t.text == pend["value"] for el in run.elements for t in el.texts)
    s2 = client.get(f"/api/jobs/{job_id}/labels").json()
    assert s2["pending"] == [] and s2["applied"] == 1
    again = client.post(f"/api/jobs/{job_id}/labels", json={"answers": [{"answer_id": _aid(), "question_id": ans["question_id"], "answer": "right"}]})
    assert again.json()["results"][0]["status"] == "locked"
    assert client.post(f"/api/jobs/{job_id}/labels/undo", json={"answer_id": ans["answer_id"]}).status_code == 409
    nxt = client.get(f"/api/jobs/{job_id}/label-queue?limit=60").json()["questions"]
    assert ans["question"]["element_id"] not in {q["element_id"] for q in nxt}
    assert client.post(f"/api/jobs/{job_id}/labels/apply").json()["applied"] == 0  # 沒有要套用的就不重跑


# ====================================================================== 同意的工作（原生 PDF：角色題）


def test_consented_job_syncs_to_store(client, roles_job, tmp_path):
    """同意的工作：確認與標錯進回饋資料庫（samples/ 的 .feedback.json），重送不重複、復原後拿掉；FeedbackStore 讀得懂。"""
    import mortise.api.app as appmod
    from mortise.eval.feedback import FeedbackStore

    qs = client.get(f"/api/jobs/{roles_job}/label-queue?limit=20").json()["questions"]
    assert qs and all(q["field"] == "role" and q["kind"] == "role" for q in qs)  # 原生 PDF 的字是精確的：只有角色題
    other = next(r for r in qs[2]["choices"] if r != qs[2]["system_value"])
    batch = [{"answer_id": _aid(), "question_id": qs[0]["id"], "answer": "right"},
             {"answer_id": _aid(), "question_id": qs[1]["id"], "answer": "right"},
             {"answer_id": _aid(), "question_id": qs[2]["id"], "answer": "wrong", "value": other}]
    bad = client.post(f"/api/jobs/{roles_job}/labels", json={"answers": [{"answer_id": _aid(), "question_id": qs[3]["id"], "answer": "wrong", "value": "banner"}]})
    assert bad.json()["results"][0]["status"] == "invalid"
    assert [x["status"] for x in client.post(f"/api/jobs/{roles_job}/labels", json={"answers": batch}).json()["results"]] == ["saved"] * 3
    client.post(f"/api/jobs/{roles_job}/labels", json={"answers": batch})
    samples = Path(appmod.JOBS.feedback_root) / "samples"
    fb_path = next(samples.glob(f"{roles_job}__*.feedback.json"))

    def quick(key):
        return [x for x in json.loads(fb_path.read_text(encoding="utf-8")).get(key, []) if (x.get("sampling") or {}).get("source") == "quick_label"]

    assert len(quick("confirmations")) == 2 and len(quick("issues")) == 1
    assert quick("issues")[0]["target_stage"] == 4 and quick("issues")[0]["field"] == "role" and quick("issues")[0]["tags"] == ["role_wrong"]
    client.post(f"/api/jobs/{roles_job}/labels/undo", json={})
    assert len(quick("confirmations")) == 2 and quick("issues") == []
    st = FeedbackStore(tmp_path / "store")
    assert st.import_sample_dir(samples) >= 1
    rows = [r for r in st.to_annotations() if (r.get("sampling") or {}).get("source") == "quick_label"]
    assert len(rows) == 2 and all(r["stage"] == 4 and r["field"] == "role" and r["corrected"] is False and r["system_confidence"] is not None for r in rows)


# ====================================================================== 模擬標註 60 題 → 校準、OCR 訓練資料


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def judge(system_text: str, truth: list[str]) -> tuple[str, str | None]:
    """模擬的標註員：看得到真值。系統的字是某一行真值（或其中一段）→ 對；否則錯，長度相近的就打上正確的字。"""
    s = _norm(system_text)
    tn = [_norm(t) for t in truth]
    if any(s == t or (len(s) >= 2 and s in t) for t in tn):
        return "right", None
    best = max(tn, key=lambda t: difflib.SequenceMatcher(None, s, t).ratio())
    if difflib.SequenceMatcher(None, s, best).ratio() >= 0.6 and 0.75 <= len(s) / max(1, len(best)) <= 1.33:
        return "wrong", best
    return "wrong", None


def simulate(client, job_id: str, truth: list[str], target: int = 60, batch: int = 20) -> dict:
    """一批一批答到 target 題（對＋錯）；角色題跳過（沒有真值）。回傳統計。"""
    n = 0
    stats = {"right": 0, "wrong": 0, "typed": 0, "skip": 0, "rounds": 0}
    while n < target:
        qs = client.get(f"/api/jobs/{job_id}/label-queue?limit={batch}").json()["questions"]
        if not qs:
            break
        stats["rounds"] += 1
        answers = []
        for q in qs:
            if q["field"] != "text":
                answers.append({"answer_id": _aid(), "question_id": q["id"], "answer": "skip"})
                stats["skip"] += 1
                continue
            ans, value = judge(q["system_value"], truth)
            answers.append({"answer_id": _aid(), "question_id": q["id"], "answer": ans, **({"value": value} if value else {})})
            stats[ans] += 1
            stats["typed"] += bool(value)
            n += 1
        r = client.post(f"/api/jobs/{job_id}/labels", json={"answers": answers})
        assert all(x["status"] == "saved" for x in r.json()["results"])
    stats["answered"] = n
    return stats


def test_simulated_60_answers_calibrate_and_ocr_dataset(client, tmp_path):
    """合成掃描（有真值）上模擬標註 60 題以上：回饋格式讀得懂、標註筆數對得上、分層加權校準用得到抽題機率；
    確認的行變成 OCR 正樣本（標籤是系統讀到、使用者確認的字），打了字的行在套用前也記成修正（ocr_dataset 讀工作目錄的修正單，所以套用後才收）。"""
    from mortise.eval.feedback import (Confirmation, Feedback, FeedbackStore, FlaggedIssue, calibration_from_annotations, calibration_from_labels,
                                       labeling_summary, labels_feedback_items)
    from mortise.eval.ocr_dataset import build_dataset, clean_label

    data, truth = _scan_image()
    job_id = _upload(client, "scan2.jpg", data, "image/jpeg", consent=False)
    stats = simulate(client, job_id, truth, 60)
    assert stats["answered"] >= 60 or stats["answered"] == len([a for a in _labels(job_id)["answers"] if a["answer"] != "skip"])
    labels = _labels(job_id)
    it = labels_feedback_items(labels)
    assert len(it["confirmations"]) == stats["right"] and len(it["issues"]) == stats["wrong"] and len(it["corrections"]) <= stats["typed"]
    fb = Feedback(sample=f"{job_id}__scan2.jpg", corrections=it["corrections"], snapshots=it["snapshots"],
                  confirmations=[Confirmation(**c) for c in it["confirmations"]], issues=[FlaggedIssue(**i) for i in it["issues"]])
    st = FeedbackStore(tmp_path / "store")
    st.add(fb)
    rows = [r for r in st.to_annotations() if r["stage"] == 3 and r["field"] == "text"]
    assert len(rows) == stats["answered"]  # 「錯＋打了字」只算一筆
    assert sum(not r["corrected"] for r in rows) == stats["right"]
    summ = labeling_summary(rows, 3, "text")
    n_strat = summ["by_method"].get("stratified", 0)
    assert n_strat >= 15 and summ["by_method"].get("uncertain", 0) >= 35
    tab_all = calibration_from_annotations(rows, 3, "text")
    tab_str = calibration_from_labels(rows, 3, "text")
    assert tab_all.n_total == len(rows) and tab_str.n_total == n_strat  # 分層校準只用隨機抽的題目
    assert not tab_str.sufficient and "樣本不足" in tab_str.reason  # 60 題裡隨機抽的不到 50 筆：還不夠
    # 寫成 JSONL → 讀回 → 一樣的校準表（calibrate 子指令讀的格式）
    from mortise.eval.feedback import read_annotations

    path = tmp_path / "ann.jsonl"
    st.write_annotations(path)
    assert calibration_from_labels(read_annotations(path), 3, "text", {"calib_min_total": 10}).n_total == n_strat
    # OCR 訓練資料：沒同意的工作要加 --include-unconsented；確認的行是正樣本
    root = Path(os.environ["MORTISE_JOBS"])
    res0 = build_dataset(tmp_path / "ds0", feedback=[root / job_id], jobs_root=root)
    assert not [i for i in res0["items"] if i["source"] == "user_confirmation"]
    res = build_dataset(tmp_path / "ds", feedback=[root / job_id], jobs_root=root, include_unconsented=True)
    pos = [i for i in res["items"] if i["source"] == "user_confirmation"]
    confirmed = {c["element_id"]: c["system_value"] for c in it["confirmations"]}
    assert pos and {i["element_id"] for i in pos} <= set(confirmed)
    assert all(i["label"] == clean_label(confirmed[i["element_id"]]) or i.get("segment_of_long_line") for i in pos)
    assert all((tmp_path / "ds" / i["image"]).exists() and i["consented"] is False for i in pos)
    short = [e for e, v in confirmed.items() if 0 < len(clean_label(v)) <= 25]
    assert {i["element_id"] for i in pos} >= set(short)
