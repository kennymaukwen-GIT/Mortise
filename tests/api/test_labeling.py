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
    # 最沒把握的：文字題在前、角色題在後，各自信心值由低到高；沒被挑到的文字題信心值都不比挑到的低（分層抽走的除外）
    groups = [c.group for c, _ in unc]
    assert groups == sorted(groups, key=lambda g: g != "text") and groups[0] == "text"
    for g in ("text", "role"):
        confs = [c.confidence for c, _ in unc if c.group == g]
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
    """mode="stratified" 只用隨機抽到的題目；沒有層的資訊時權重退回 1 ÷ 出題當下的機率；mode="all" 就是不加權。"""
    from mortise.eval.feedback import calibration_from_annotations, calibration_from_labels, labeling_summary

    rows = []
    # 0.9 那一箱：隨機抽的 6 筆對（機率 0.5，權重 2）、2 筆錯（機率 1，權重 1）→ 加權可靠度 12/14
    for k in range(8):
        rows.append({"stage": 3, "field": "text", "system_confidence": 0.92, "corrected": k >= 6,
                     "sampling": {"method": "stratified", "inclusion_probability": 0.5 if k < 6 else 1.0}})
    # 0.3 那一箱：隨機抽的 3 對 3 錯（權重 1）
    for k in range(6):
        rows.append({"stage": 3, "field": "text", "system_confidence": 0.31, "corrected": k >= 3, "sampling": {"method": "stratified", "inclusion_probability": 1.0}})
    # 最沒把握的：全部錯
    for k in range(20):
        rows.append({"stage": 3, "field": "text", "system_confidence": 0.33, "corrected": True, "sampling": {"method": "uncertain", "inclusion_probability": 1.0}})
    params = {"calib_min_total": 10, "calib_min_per_bin": 5, "calib_min_bins": 2, "calib_min_each": 3}
    tab = calibration_from_labels(rows, 3, "text", params, mode="stratified")
    assert tab.sufficient and tab.n_total == 14 and tab.scope.endswith(":stratified")
    b9 = next(b for b in tab.bins if b.lo <= 0.92 < b.hi)
    b3 = next(b for b in tab.bins if b.lo <= 0.31 < b.hi)
    assert b9.accuracy == pytest.approx(12 / 14) and b3.accuracy == pytest.approx(0.5)
    allt = calibration_from_labels(rows, 3, "text", params, mode="all")
    assert allt.to_dict() == calibration_from_annotations(rows, 3, "text", params, weighting="none").to_dict()
    assert next(b for b in allt.bins if b.lo <= 0.31 < b.hi).accuracy < 0.5
    with pytest.raises(ValueError):
        calibration_from_labels(rows, 3, "text", params, mode="nope")
    s = labeling_summary(rows, 3, "text", {"calib_min_total": 50, "calib_min_each": 5})
    assert s["rows"] == 34 and s["by_method"] == {"stratified": 14, "uncertain": 20} and s["more_total"] == 16
    assert s["stratified_weight_sum"] == pytest.approx(6 * 2 + 2 + 6)


def _row(sample: str, conf: float, method: str | None, stratum: str = "", size: int = 0, wrong: bool = False) -> dict:
    r = {"sample": sample, "stage": 3, "field": "text", "system_confidence": conf, "corrected": wrong}
    if method:
        r["sampling"] = {"method": method, "stratum": stratum, "stratum_size": size, "inclusion_probability": 1.0 if method == "uncertain" else 0.1}
    return r


def test_design_weights_and_auto_weighting():
    """每筆標註代表幾個元素（事後依實際答了幾題算）：
    stratified：層的大小 ÷ 那一層分層抽到的題數；combined：「最沒把握的」問到的信心值以下每題代表自己，以上由分層抽到的代表剩下的。
    calibration_from_annotations：資料帶抽題資訊時自動加權（scope 有 :weighted），沒有抽題資訊的舊資料和以前一樣。"""
    from mortise.eval.feedback import build_calibration, calibration_from_annotations, calibration_from_labels, label_design_weights

    lo, hi = "text:0.50-0.70", "text:0.85-0.95"
    rows = [_row("j1", 0.52, "uncertain", lo, 10, True), _row("j1", 0.57, "uncertain", lo, 10, True), _row("j1", 0.60, "uncertain", lo, 10),  # 門檻 0.60
            _row("j1", 0.55, "stratified", lo, 10), _row("j1", 0.65, "stratified", lo, 10),  # 一題在門檻以下、一題在以上
            _row("j1", 0.90, "stratified", hi, 40), _row("j1", 0.93, "stratified", hi, 40, True),
            _row("j2", 0.91, "stratified", hi, 8),  # 另一份工作：各算各的
            _row("j1", 0.97, None, wrong=True)]  # 使用者自己動手改的（不是快速檢查）
    assert label_design_weights(rows, "stratified") == [None, None, None, 5.0, 5.0, 20.0, 20.0, 8.0, None]
    # combined：j1 的 0.50-0.70 那一層 10 題裡，門檻以下問過 4 題，剩下 6 題由門檻以上那 1 題分層題目代表
    assert label_design_weights(rows, "combined") == [1.0, 1.0, 1.0, 1.0, 6.0, 20.0, 20.0, 8.0, 1.0]
    with pytest.raises(ValueError):
        label_design_weights(rows, "all")
    params = {"calib_min_total": 5, "calib_min_per_bin": 2, "calib_min_bins": 2, "calib_min_each": 1}
    auto = calibration_from_annotations(rows, 3, "text", params)
    assert auto.scope == "3:text:weighted" and auto.n_total == len(rows)
    assert auto.to_dict() == calibration_from_labels(rows, 3, "text", params).to_dict()
    b9 = next(b for b in auto.bins if b.lo <= 0.93 < b.hi)  # 0.9 那一箱：對 20＋8、錯 20＋1 → 28/49
    assert b9.n == 4 and b9.accuracy == pytest.approx(28 / 49)
    plain = calibration_from_annotations(rows, 3, "text", params, weighting="none")
    assert plain.scope == "3:text" and next(b for b in plain.bins if b.lo <= 0.93 < b.hi).accuracy == pytest.approx(2 / 4)
    # 舊資料（沒有抽題資訊）：和以前完全一樣
    old = [{k: v for k, v in r.items() if k != "sampling"} for r in rows]
    assert calibration_from_annotations(old, 3, "text", params).to_dict() == build_calibration([(r["system_confidence"], not r["corrected"]) for r in old], params, "3:text").to_dict()


def test_weighted_calibration_falls_back_to_equal_count_bins():
    """信心值擠在 0.95 以上（文字辨識常見）：等寬的 10 箱只有一箱有資料，建不出表；加權校準改用等量分箱，建得出來。
    信心值分散時照舊用等寬的 10 箱。一樣的值不會被拆到兩箱。"""
    from mortise.eval.feedback import _equal_count_edges, build_calibration, build_weighted_calibration

    rng = np.random.default_rng(3)
    conf = np.concatenate([1 - 10 ** (-rng.uniform(1.3, 4.0, 54)), np.full(6, 1.0)])  # 0.95 到 1.0，其中 6 筆剛好是 1.0
    ok = rng.random(60) < np.clip(0.2 + 0.2 * -np.log10(np.clip(1 - conf, 1e-4, 1)), 0, 1)  # 信心值越高越常對
    items = [(float(c), bool(k), 1.0) for c, k in zip(conf, ok)]
    plain = build_calibration([(c, k) for c, k, _ in items])
    assert not plain.sufficient and "有效分箱不足" in plain.reason  # 舊的算法（等寬）：建不出來
    tab = build_weighted_calibration(items, scope="3:text:weighted")
    assert tab.sufficient and tab.scope == "3:text:weighted:quantile" and tab.n_total == 60
    assert tab.bins[0].lo == 0.0 and tab.bins[-1].hi == 1.0 and all(a.hi == b.lo for a, b in zip(tab.bins, tab.bins[1:]))
    assert sum(b.n for b in tab.bins) == 60 and 4 <= len(tab.bins) <= 6 and all(b.n >= 5 for b in tab.bins)
    assert tab.knots_y == sorted(tab.knots_y) and tab.knots_x == sorted(tab.knots_x) and len(tab.knots_x) == len(tab.bins)
    assert 0.0 <= tab.calibrate(0.999) <= 1.0 and tab.calibrate(0.96) <= tab.calibrate(0.9999)
    assert tab.bins[-1].n >= 6  # 六筆 1.0 在同一箱
    assert _equal_count_edges([0.5] * 10, 4) == [0.0, 1.0] and _equal_count_edges([0.2, 0.2, 0.2, 0.8, 0.8, 0.8], 2) == [0.0, 0.5, 1.0]
    # 信心值分散：等寬的 10 箱（沒有 :quantile）
    spread = [(float(c), bool(rng.random() < c), 1.0) for c in rng.uniform(0.05, 1.0, 200)]
    t2 = build_weighted_calibration(spread, scope="x")
    assert t2.sufficient and t2.scope == "x" and len(t2.bins) == 10


def test_mixing_random_checks_fixes_calibration_bias():
    """為什麼要混入分層隨機抽的題目（合成母體，真正的可靠度是信心值的三次方；每次 8 份工作各答 20 題，重複 12 次）：
    只挑最沒把握的 → 高信心那一段沒有樣本，校準後的平均誤差比混入隨機題目的大得多；
    加權後表上的 ECE 接近「所有行」真正的校準誤差，不加權的 ECE 高估（問過的題目裡低信心的佔太多）。"""
    from mortise.api import labeling as L
    from mortise.eval import feedback as F

    rng = np.random.default_rng(20261206)
    truth = lambda c: np.clip(np.asarray(c, dtype=float) ** 3, 0.02, 0.995)  # noqa: E731
    err = {"mixed": [], "uncertain": []}
    ece = {"plain": [], "weighted": [], "true": []}
    for _ in range(12):
        rows = {"mixed": [], "uncertain": []}
        confs = []
        for j in range(8):
            conf = np.minimum(1.0, rng.beta(8, 1.1, 120))
            low = rng.random(120) < 0.12
            conf[low] = rng.uniform(0.2, 0.85, int(low.sum()))
            ok = rng.random(120) < truth(conf)
            confs.append(conf)
            cands = []
            for i in range(120):
                eid = f"p001-t-{i:08x}"
                cands.append(L.Cand(L.question_id("text", 0, eid, "text"), "text_line", "text", 0, eid, "text", 3, "x", float(conf[i]), (0, 0, 1, 0.1)))
            seed = f"sim-{j}-{rng.integers(1 << 30)}"
            for c in cands:
                c.u = L._u01(seed, c.id)
                c.stratum = L._stratum("text", c.confidence, L.DEFAULT_PARAMS["strata_cuts"])
            right = {c.id: bool(ok[i]) for i, c in enumerate(cands)}
            for name, share in (("mixed", L.DEFAULT_PARAMS["random_share"]), ("uncertain", 0.0)):
                for c, s in L.select(cands, {"answers": []}, 20, dict(L.DEFAULT_PARAMS, random_share=share)):
                    rows[name].append({"sample": f"j{j}", "stage": 3, "field": "text", "system_confidence": c.confidence, "corrected": not right[c.id], "sampling": s})
        allc = np.concatenate(confs)
        p = {"calib_min_total": 30}
        for name in ("mixed", "uncertain"):
            t = F.calibration_from_annotations(rows[name], 3, "text", p, weighting="none")
            assert t.sufficient
            err[name].append(float(np.mean(np.abs(np.interp(allc, t.knots_x, t.knots_y) - truth(allc)))))
        ece["plain"].append(F.calibration_from_annotations(rows["mixed"], 3, "text", p, weighting="none").ece)
        ece["weighted"].append(F.calibration_from_annotations(rows["mixed"], 3, "text", p).ece)
        ece["true"].append(float(np.mean(np.abs(allc - truth(allc)))))
    m = {k: float(np.mean(v)) for k, v in err.items()}
    e = {k: float(np.mean(v)) for k, v in ece.items()}
    assert m["mixed"] < 0.5 * m["uncertain"] and m["mixed"] < e["true"] < m["uncertain"]  # 混入隨機題目：校準有幫助；只挑最沒把握的：比不校準還差
    assert abs(e["weighted"] - e["true"]) < 0.05 < e["plain"] - e["true"]  # 加權的 ECE 才是所有行的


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
    # 文字題：那一行以外的地方刷淡（看得出問的是哪一行）；行本身不變。角色題沒有 focus
    tq = next(q for q in qs if q["field"] == "text")
    assert "&focus=" in tq["image"] and len(tq["focus"]) == 4 and all(q["focus"] is None and "&focus=" not in q["image"] for q in qs if q["field"] == "role")
    assert tq["box"][0] <= tq["focus"][0] < tq["focus"][2] <= tq["box"][2] and tq["box"][1] <= tq["focus"][1] < tq["focus"][3] <= tq["box"][3]
    faded = client.get(tq["image"])
    plain = client.get(re.sub(r"&focus=[^&]+", "", tq["image"]))
    assert faded.status_code == plain.status_code == 200 and faded.headers["ETag"] != plain.headers["ETag"]
    fa = np.asarray(Image.open(io.BytesIO(faded.content)).convert("L"), dtype=float)
    pl = np.asarray(Image.open(io.BytesIO(plain.content)).convert("L"), dtype=float)
    assert fa.shape == pl.shape
    hh, ww = fa.shape
    fy0, fy1 = ((tq["focus"][k] - tq["box"][1]) / (tq["box"][3] - tq["box"][1]) for k in (1, 3))
    inside = slice(int(hh * (fy0 + 0.25 * (fy1 - fy0))), max(int(hh * (fy0 + 0.25 * (fy1 - fy0))) + 1, int(hh * (fy1 - 0.25 * (fy1 - fy0)))))
    assert abs(fa[inside, ww // 3: 2 * ww // 3].mean() - pl[inside, ww // 3: 2 * ww // 3].mean()) < 6  # 行本身沒變
    assert fa[:2].mean() > pl[:2].mean() + 0.3 * (255 - pl[:2].mean()) - 3  # 最上面兩列（行的外面）變淡了
    assert client.get(tq["image"].split("&focus=")[0] + "&focus=1,2").status_code == 422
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
    assert s["consented"] is False and s["calibration"] is None and s["orphaned"] == []  # 每答一題不算全伺服器的統計
    # 「再累積 N 筆」只算會進到校準的答案（勾了同意的工作）：這份沒同意的工作的 5 筆不算進去
    cal = client.get(f"/api/jobs/{job_id}/labels").json()["calibration"]
    assert cal["this_job"] == 5 and cal["counted"] is False and cal["scope"] == "consented"
    assert cal["rows"] == 0 and cal["more_answers"] >= 50 and cal["ready"] is False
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
    # 校正提示：沒勾同意的工作不算進去（counted false）；?calibration=false 不算校準（結果卡片的入口用）
    s = client.get(f"/api/jobs/{job_id}/labels").json()
    assert s["consented"] is False and s["calibration"]["counted"] is False and s["calibration"]["scope"] == "consented"
    assert client.get(f"/api/jobs/{job_id}/labels?calibration=false").json()["calibration"] is None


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


def test_export_bundle_carries_labels(client, scan, tmp_path):
    """沒勾同意的工作：答案只能跟著匯出的回饋包走。add_job_labels 把快速檢查的答案併進匯出的回饋，回饋包寫出、讀回後
    標註資料筆數對得上（套用過的那一筆「錯＋改字」只算一筆修正）、重複併入不重複；
    網頁「檔案」選單的匯出（GET /feedback/export）也帶上（feedback_api.py 的 _job_feedback 呼叫 add_job_labels）。"""
    import zipfile

    from mortise.api import feedback_api
    from mortise.eval.feedback import FeedbackStore, add_job_labels, write_bundle

    job_id, _ = scan
    pipe = _pipe(job_id)
    s = client.get(f"/api/jobs/{job_id}/labels").json()
    assert s["answered"] >= 4 and s["applied"] == 1
    _, fb = feedback_api._job_feedback(pipe, job_id)
    n_cor = len(fb.corrections)
    fb = add_job_labels(fb, pipe.dir)
    quick_c = [c for c in fb.confirmations if (c.sampling or {}).get("source") == "quick_label"]
    quick_i = [i for i in fb.issues if (i.sampling or {}).get("source") == "quick_label"]
    assert len(quick_c) == s["right"] and len(quick_i) == s["wrong"]
    assert len(fb.corrections) == n_cor  # 已經套用的修正在工作的修正單裡，不重複加
    before = (len(fb.confirmations), len(fb.issues), len(fb.corrections))
    fb = add_job_labels(fb, pipe.dir)  # 再併一次：不重複
    assert (len(fb.confirmations), len(fb.issues), len(fb.corrections)) == before
    source = pipe.dir / pipe.state["source"]
    zpath = write_bundle(tmp_path / "scan.mortise-feedback.zip", source, pipe.state.get("filename") or source.name, fb)
    st = FeedbackStore(tmp_path / "store")
    st.import_bundle(zpath)
    rows = [r for r in st.to_annotations() if r["stage"] == 3 and r["field"] == "text" and (r.get("sampling") or {}).get("source") == "quick_label"]
    assert len(rows) == s["answered"] and sum(not r["corrected"] for r in rows) == s["right"]
    assert all(r["system_confidence"] is not None and r["sampling"]["method"] in ("stratified", "uncertain") for r in rows)
    assert sum(1 for r in rows if r["kind"] == "correction" and r.get("flagged")) == 1
    # 網頁的匯出
    r = client.get(f"/api/jobs/{job_id}/feedback/export")
    assert r.status_code == 200
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        name = next(n for n in z.namelist() if n.endswith(".feedback.json"))
        data = json.loads(z.read(name).decode("utf-8"))
    got = [c for c in data.get("confirmations", []) if (c.get("sampling") or {}).get("source") == "quick_label"]
    flagged = [i for i in data.get("issues", []) if (i.get("sampling") or {}).get("source") == "quick_label"]
    assert len(got) == s["right"] and len(flagged) == s["wrong"]  # feedback_api._job_feedback 呼叫 add_job_labels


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
    tab_all = calibration_from_annotations(rows, 3, "text")  # calibrate 子指令用的：資料帶抽題資訊，自動加權
    tab_str = calibration_from_labels(rows, 3, "text", mode="stratified")
    # 合成掃描的信心值擠在 0.95 以上：等寬分箱不夠用時改用等量分箱（scope 多一段 :quantile），60 題就建得出表
    assert tab_all.n_total == len(rows) and tab_all.scope.startswith("3:text:weighted") and tab_str.n_total == n_strat  # 分層校準只用隨機抽的題目
    assert tab_all.sufficient and tab_all.ece is not None and tab_all.knots_y == sorted(tab_all.knots_y), tab_all.reason
    assert not tab_str.sufficient and "樣本不足" in tab_str.reason  # 60 題裡隨機抽的不到 50 筆：還不夠
    # 權重：這些答案一共代表的行數，大約就是這份工作可以出的文字題數（跳過的、抽不到的層沒有人代表，所以只會少不會多）
    from mortise.api import labeling as L
    from mortise.eval.feedback import label_design_weights, read_annotations

    n_text = sum(c.group == "text" for c in L.candidates(_pipe(job_id), job_id))
    w = label_design_weights(rows, "combined")
    assert all(x is not None and x >= 1.0 for x in w)
    assert max(w) > 1.0 or len(rows) == n_text  # 整份都問完了（這一頁只有六十幾行）：每筆只代表自己
    assert 0.8 * n_text <= sum(w) <= n_text + 1e-6
    # 寫成 JSONL → 讀回 → 一樣的校準表（calibrate 子指令讀的格式）
    path = tmp_path / "ann.jsonl"
    st.write_annotations(path)
    back = read_annotations(path)
    assert calibration_from_annotations(back, 3, "text").to_dict() == tab_all.to_dict()
    assert calibration_from_labels(back, 3, "text", {"calib_min_total": 10}, mode="stratified").n_total == n_strat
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


# ====================================================================== 審查 2026-12-06 之後的修正：重新對位、兩個視窗、鎖、邊界


def _photo_jpeg(seed: int = 7) -> bytes:
    """虛構的 tests/fixtures/doc_a4.pdf 拍成平放的手機照片（與 web/e2e/make_photo.py 的 flat 相同）。"""
    from mortise.eval import synth

    page, _ = synth.render_pdf_page(FX / "doc_a4.pdf", 0, dpi=110.0)
    photo, _, _ = synth.degrade(page, "photo", seed, strength=0.6)
    buf = io.BytesIO()
    Image.fromarray(np.ascontiguousarray(photo)).save(buf, "JPEG", quality=88)
    return buf.getvalue()


def _texts(job_id: str) -> dict[str, str]:
    from mortise.eval.runner import load_artifacts

    return {t.id: t.text for el in load_artifacts(_pipe(job_id)).elements for t in el.texts}


def _pdf_text(client, job_id: str) -> str:
    import pypdfium2 as pdfium

    r = client.get(f"/api/jobs/{job_id}/download/pdf")
    assert r.status_code == 200
    doc = pdfium.PdfDocument(r.content)
    return re.sub(r"\s+", "", "".join(doc[i].get_textpage().get_text_range() for i in range(len(doc))))


def _answer_and_apply(client, job_id: str, n_fix: int, tag: str, n_right: int = 3) -> tuple[list[dict], list[dict]]:
    """答 n_fix 題「錯＋改字」（字是 tag 1、tag 2…）、n_right 題「對」，再套用。回傳（改字的題目、答對的題目）。"""
    qs = [q for q in client.get(f"/api/jobs/{job_id}/label-queue?limit=20").json()["questions"] if q["field"] == "text"]
    fix, ok = qs[:n_fix], qs[n_fix:n_fix + n_right]
    answers = [{"answer_id": _aid(), "question_id": q["id"], "answer": "wrong", "value": f"{tag} {k + 1}"} for k, q in enumerate(fix)]
    answers += [{"answer_id": _aid(), "question_id": q["id"], "answer": "right"} for q in ok]
    assert {x["status"] for x in client.post(f"/api/jobs/{job_id}/labels", json={"answers": answers}).json()["results"]} == {"saved"}
    r = client.post(f"/api/jobs/{job_id}/labels/apply")
    assert r.status_code == 202 and r.json()["applied"] == n_fix
    assert _wait(client, job_id)["status"] == "done"
    return fix, ok


def _rerun_page(client, job_id: str, kind: str) -> None:
    """改紙張大小（B5，和偵測到的 A4 不同）或把四角各拉 2 像素：從②重跑（工作影像變了，③④的元素位置與編號跟著變）。"""
    if kind == "size":
        body = [{"field": "size", "value": {"width": 182, "height": 257, "unit": "mm"}}]
    else:
        g = client.get(f"/api/jobs/{job_id}/pages/1/geometry").json()
        body = [{"field": "corners", "page": 1, "value": [[p[0] + 2, p[1] + 2] for p in g["corners"]]}]
    assert client.post(f"/api/jobs/{job_id}/corrections", json=body).status_code == 202
    assert _wait(client, job_id)["status"] == "done"


@pytest.fixture(scope="module")
def photo_job(client):
    return _upload(client, "phone.jpg", _photo_jpeg(7), "image/jpeg", consent=False)


def test_match_anchor_rules():
    """對位的判斷（原圖座標）：重疊多、字像 → 同一個；表格裡短短的數字外框寬窄差很多，但中心很近、字像 → 同一個；
    相鄰的一行（不重疊、差一個行高以上）→ 不是；一個新元素只給一個錨點。"""
    from mortise.api.labeling import _match

    line = (100.0, 100.0, 300.0, 120.0)
    assert _match([("a", line, "第一季營收")], [("n1", (101.0, 101.0, 299.0, 121.0), "第一季營收"), ("n2", (100.0, 125.0, 300.0, 145.0), "第一季營收")]) == {"a": "n1"}
    num = (500.0, 300.0, 524.0, 312.0)
    assert _match([("b", num, "1 ,480")], [("m", (503.0, 302.0, 540.0, 315.0), "1.480")]) == {"b": "m"}
    assert _match([("c", line, "第一季營收")], [("next", (100.0, 124.0, 300.0, 144.0), "第二季營收")]) == {}
    two = _match([("x", line, "合計"), ("y", (100.0, 101.0, 300.0, 121.0), "合計")], [("only", (100.0, 100.0, 300.0, 120.0), "合計")])
    assert len(two) == 1 and list(two.values()) == ["only"]


def test_applied_fixes_survive_page_rerun(client, photo_job):
    """審查 H1：快速檢查改了 2 行字並套用之後，改紙張大小、再拉四角（都從②重跑、元素編號全換）：
    改好的字仍在③與下載的 PDF 裡、/labels 仍是已套用且鎖定、沒有對不到的；答過的題目對到新的元素，不會再問。"""
    from mortise.api import labeling as L

    job_id = photo_job
    fix, ok = _answer_and_apply(client, job_id, 2, "QL KEEP")
    fixed_ids = [q["element_id"] for q in fix]
    assert all(_texts(job_id)[e] == f"QL KEEP {k + 1}" for k, e in enumerate(fixed_ids))
    anchors = json.loads((_pipe(job_id).dir / "anchors.json").read_text(encoding="utf-8"))["elements"]
    assert set(fixed_ids) <= set(anchors) and all(anchors[e]["geom"]["source_to_page"] for e in fixed_ids)
    before = set(_texts(job_id))
    for kind in ("size", "corners"):
        _rerun_page(client, job_id, kind)
        now = _texts(job_id)
        assert len(set(now) & before) <= len(fixed_ids) + 1  # 編號幾乎全換了（不然這個測試沒有測到東西）
        assert [now.get(e) for e in fixed_ids] == ["QL KEEP 1", "QL KEEP 2"], kind  # 改好的字還在，編號對回原來的
        pdf = _pdf_text(client, job_id)
        assert "QLKEEP1" in pdf and "QLKEEP2" in pdf, kind
        s = client.get(f"/api/jobs/{job_id}/labels").json()
        assert (s["applied"], s["pending"], s["orphaned"]) == (2, [], []), kind
        ans = next(a for a in _labels(job_id)["answers"] if a.get("value") == "QL KEEP 1")
        lk = client.post(f"/api/jobs/{job_id}/labels", json={"answers": [{"answer_id": _aid(), "question_id": ans["question_id"], "answer": "right"}]})
        assert lk.json()["results"][0]["status"] == "locked"
        # 答過的（含答「對」的）都對到現在的元素；新的題目不包含它們
        pipe = _pipe(job_id)
        labels = _labels(job_id)
        ctx = L._context(pipe, job_id, labels)
        targets = {ctx.target(a["question"]["page_index"], a["question"]["element_id"]) for a in labels["answers"]}
        # 改成 B5 時，系統這次沒讀到表格裡的「1 12」（那一行不在新的③裡）：對不到是對的，其他都要對到
        assert set(fixed_ids) <= targets and len(targets - {None}) >= len(labels["answers"]) - 1, kind
        qs = client.get(f"/api/jobs/{job_id}/label-queue?limit=60").json()["questions"]
        assert not ({q["element_id"] for q in qs} & (targets - {None})), kind
        before = set(now)


def test_lost_anchor_unlocks_then_orphans(client, monkeypatch):
    """錨點檔不見了（例如這個功能上線前套用的修正）：下一次送修正（改紙張大小）時補記，字仍保住。
    補記也失敗時：②重跑後那一行的字回到系統讀的，/labels 不再說「已套用」，而是用題目快照對到新元素、列成待套用（解鎖）；
    再套用一次就回來。題目快照也對不到時列在 orphaned，可以復原。"""
    from mortise.api import labeling as L

    job_id = _upload(client, "phone2.jpg", _photo_jpeg(7), "image/jpeg", consent=False)
    fix, _ = _answer_and_apply(client, job_id, 1, "QL LOST", n_right=0)
    pipe_dir = _pipe(job_id).dir
    (pipe_dir / "anchors.json").unlink()
    _rerun_page(client, job_id, "size")
    assert _texts(job_id).get(fix[0]["element_id"]) == "QL LOST 1"  # 送改大小時補記了錨點
    monkeypatch.setattr(L, "capture_anchors", lambda pipe, new=(): 0)  # 模擬記不到錨點
    (pipe_dir / "anchors.json").unlink()
    _rerun_page(client, job_id, "corners")
    assert "QL LOST 1" not in _texts(job_id).values()  # 沒有錨點：③對不回來
    s = client.get(f"/api/jobs/{job_id}/labels").json()
    assert s["applied"] == 0 and s["orphaned"] == [] and len(s["pending"]) == 1
    new_id = s["pending"][0]["element_id"]
    assert new_id != fix[0]["element_id"] and new_id in _texts(job_id)
    r = client.post(f"/api/jobs/{job_id}/labels/apply")
    assert r.json()["applied"] == 1 and _wait(client, job_id)["status"] == "done"
    assert _texts(job_id)[new_id] == "QL LOST 1"
    assert client.get(f"/api/jobs/{job_id}/labels").json()["applied"] == 1
    # 錨點與題目快照都對不到（那一塊被裁掉）：列為對不到、不鎖定
    (pipe_dir / "anchors.json").unlink(missing_ok=True)
    path = pipe_dir / "labels" / "labels.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    for a in data["answers"]:
        a["question"]["anchor"]["box"] = [0.9, 0.0, 0.95, 0.004]
        a["question"]["anchor"]["text"] = "zzzz"
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    _rerun_page(client, job_id, "corners")
    s = client.get(f"/api/jobs/{job_id}/labels").json()
    assert s["applied"] == 0 and s["pending"] == [] and [o["value"] for o in s["orphaned"]] == ["QL LOST 1"]
    assert client.post(f"/api/jobs/{job_id}/labels/undo", json={"answer_id": s["orphaned"][0]["answer_id"]}).status_code == 200


def test_apply_from_two_windows_once(client, scan):
    """審查：兩個視窗同時按「套用」——伺服器在鎖裡算還沒套用的，只加一次修正單（另一個回 applied 0）。"""
    import threading

    job_id, _ = scan
    assert _wait(client, job_id)["status"] == "done"
    q = next(q for q in client.get(f"/api/jobs/{job_id}/label-queue?limit=20").json()["questions"] if q["field"] == "text")
    client.post(f"/api/jobs/{job_id}/labels", json={"answers": [{"answer_id": _aid(), "question_id": q["id"], "answer": "wrong", "value": "TWO TABS"}]})
    out = []
    ts = [threading.Thread(target=lambda: out.append(client.post(f"/api/jobs/{job_id}/labels/apply").json()["applied"])) for _ in range(2)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert sorted(out) == [0, 1]
    assert sum(1 for c in _pipe(job_id).corrections if c.new_value == "TWO TABS") == 1
    assert _wait(client, job_id)["status"] == "done"


def test_dataset_sync_shares_lock_and_get_is_read_only(client, roles_job):
    """審查：同意的工作，快速檢查同步回饋庫和一般修正同時寫，修正單不會遺失；GET /labels 不寫任何檔案；
    還沒套用的改字（角色）也以 lbl- 修正單進回饋庫（附系統當時的值），套用後換成工作的修正單。"""
    import threading

    import mortise.api.app as appmod
    from mortise.pipeline.runner import user_correction

    assert _wait(client, roles_job)["status"] == "done"
    fb_path = appmod.JOBS.update_dataset(roles_job, lambda d: d)  # 同意的工作：回饋庫的檔案（還沒有就建一個）
    assert fb_path is not None and fb_path.exists()
    qs = client.get(f"/api/jobs/{roles_job}/label-queue?limit=20").json()["questions"]
    stop = threading.Event()

    def churn():
        k = 0
        while not stop.is_set():
            q = qs[k % 3]
            client.post(f"/api/jobs/{roles_job}/labels", json={"answers": [{"answer_id": _aid(), "question_id": q["id"], "answer": "right"}]})
            client.post(f"/api/jobs/{roles_job}/labels/undo", json={})
            k += 1

    workers = [threading.Thread(target=churn) for _ in range(3)]
    for w in workers:
        w.start()
    pid = qs[0]["element_id"]
    cors = [user_correction(5, "font_family", f"Lock Font {i}", pid, 0, n=900 + i) for i in range(10)]
    try:
        for c in cors:
            appmod.JOBS.record_corrections(roles_job, [c])
    finally:
        stop.set()
        for w in workers:
            w.join()
    data = json.loads(fb_path.read_text(encoding="utf-8"))
    assert {c.id for c in cors} <= {c.get("id") for c in data["corrections"]}
    # GET /labels 只讀
    mtime = fb_path.stat().st_mtime_ns
    client.get(f"/api/jobs/{roles_job}/labels")
    assert fb_path.stat().st_mtime_ns == mtime
    # 還沒套用的改角色 → lbl- 修正單（附系統值）；套用後換成工作的修正單
    q = qs[4]
    other = next(r for r in q["choices"] if r != q["system_value"])
    client.post(f"/api/jobs/{roles_job}/labels", json={"answers": [{"answer_id": _aid(), "question_id": q["id"], "answer": "wrong", "value": other}]})
    lbl = [c for c in json.loads(fb_path.read_text(encoding="utf-8"))["corrections"] if str(c.get("id", "")).startswith("lbl-")]
    assert len(lbl) == 1 and lbl[0]["new_value"] == other and lbl[0]["system_value"] == q["system_value"] and lbl[0]["system_confidence"] is not None
    assert client.post(f"/api/jobs/{roles_job}/labels/apply").json()["applied"] == 1
    assert _wait(client, roles_job)["status"] == "done"
    after = json.loads(fb_path.read_text(encoding="utf-8"))["corrections"]
    assert not [c for c in after if str(c.get("id", "")).startswith("lbl-")]
    assert [c for c in after if c.get("new_value") == other and c.get("element_id") == q["element_id"]]


def test_crop_rejects_huge_numbers_and_deleted_job_stays_deleted(client, scan, tmp_path):
    """審查（低）：裁切範圍給 1e308 回 422（不是 500）；工作刪掉之後寫回答不會重新長出 labels/；沒有 job.json 的過期目錄會被清掉。"""
    import mortise.api.app as appmod
    from fastapi import HTTPException

    from mortise.api import labeling as L

    job_id, _ = scan
    for qs in ("box=0,0,1e308,1e308", "box=0,0,1,1&focus=0,0,1e308,1e308", "box=-1e9,0,1,1"):
        assert client.get(f"/api/jobs/{job_id}/pages/1/crop?{qs}").status_code == 422, qs
    gone = tmp_path / "gone-job"
    gone.mkdir()

    class P:
        dir = gone

    with pytest.raises(HTTPException) as e:
        L._write(P(), {"answers": []})
    assert e.value.status_code == 404 and not (gone / "labels").exists()
    stale = Path(appmod.JOBS.root) / "20200101-0123456789ab"
    (stale / "labels").mkdir(parents=True)
    (stale / "labels" / "labels.json").write_text("{}", encoding="utf-8")
    os.utime(stale, (0, 0))
    assert "20200101-0123456789ab" in appmod.JOBS.purge_expired() and not stale.exists()
