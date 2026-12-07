"""判斷點的執行期：choose()／commit()／override()／note()、收集器、追蹤旁檔（規格 2.2、2.3、2.4）。

全部用手寫的假模型包（只看筆畫粗細比），不跑流水線。
"""

from __future__ import annotations

import json
import logging
import threading

import numpy as np
import pytest

from mortise.decide import model as M
from mortise.decide import runtime as R
from mortise.decide import slots as S
from mortise.decide import trace as T


def seal(pack: dict) -> dict:
    body = {k: v for k, v in pack.items() if k not in ("id", "sha256")}
    sha = M.pack_sha256(body)
    return {**body, "sha256": sha, "id": M.model_id(body["slot"], sha)}


def stroke_pack(*, tau: float = 0.5, lo: float = -1e6, hi: float = 1e6, slot: str = "s5.bold") -> dict:
    """p(粗體) = sigmoid(100 ×（筆畫粗細比 − 0.05））：只看筆畫粗細比的假模型。"""
    cols = list(S.columns(slot))
    n = len(cols)
    coef = [0.0] * n
    if slot == "s5.bold":
        coef[cols.index("stroke_ratio")] = 100.0
    return seal({
        "format": M.FORMAT, "slot": slot, "schema": S.SLOTS[slot].schema, "kind": S.SLOTS[slot].kind, "features": cols,
        "ranges": {"lo": [lo] * n, "hi": [hi] * n, "margin": 0.1}, "algo": "logreg",
        "logreg": {"mean": [0.0] * n, "scale": [1.0] * n, "coef": coef, "intercept": -5.0 if slot == "s5.bold" else 0.0},
        "gbdt": None, "calibration": {"type": "none"}, "tau": tau,
    })


def row(**kw) -> dict:
    out = {f.name: 0.0 for f in S.SLOTS["s5.bold"].features}
    out.update(kw)
    return out


LABELS = list(S.BINARY_LABELS)


def models(pack=None, group="screenshot", tau=None) -> M.ModelSet:
    return M.ModelSet((M.active_model(pack or stroke_pack(), group, tau),))


def test_no_collector_means_rule():
    d = R.choose("s5.bold", "p001-t-x#0", "screenshot", [row(stroke_ratio=0.2)], LABELS, 0, 0.7)
    assert d.by == "rule" and d.choice == 0 and d.model_id is None
    R.commit(d)  # 沒有收集器：什麼都不做、不丟例外
    R.override("s5.bold", "p001-t-x#0", "true")
    R.note("s7.page_format", "p001", {"pdf": 0.5})


def test_model_used_only_when_confident_and_in_range():
    with R.collecting(models(), {0: "screenshot"}):
        d = R.choose("s5.bold", "p001-t-x#0", "screenshot", [row(stroke_ratio=0.2)], LABELS, 0, 0.7)
        assert d.by == "model" and d.choice == 1 and d.model_conf > 0.99 and not d.ood
        d2 = R.choose("s5.bold", "p001-t-x#1", "photo", [row(stroke_ratio=0.2)], LABELS, 0, 0.7)
        assert d2.by == "rule" and d2.model_id is None  # 別的分組沒有模型
    with R.collecting(models(tau=1.0), {0: "screenshot"}):
        d3 = R.choose("s5.bold", "p001-t-x#2", "screenshot", [row(stroke_ratio=0.051)], LABELS, 0, 0.7)
        assert d3.by == "rule" and d3.model_choice == 1 and d3.model_conf is not None  # 沒把握：回規則，意見照記


def test_out_of_range_is_ood_and_rule():
    with R.collecting(models(stroke_pack(lo=0.0, hi=1.0)), {0: "screenshot"}):
        d = R.choose("s5.bold", "p001-t-x#0", "screenshot", [row(stroke_ratio=0.2, chars=40.0)], LABELS, 0, 0.7)
    assert d.ood is True and d.by == "rule" and d.choice == 0
    assert d.model_choice == 1  # 模型的意見照樣算、照樣記


def test_inference_errors_never_raise(caplog):
    good = models()
    am = good.models[0]
    broken = M.ActiveModel(slot=am.slot, group=am.group, id=am.id, sha256=am.sha256, tau=am.tau, pack=am.pack,
                           compiled=M._Compiled(kind="binary", lo=am.compiled.lo, hi=am.compiled.hi, algo="logreg",
                                                mean=am.compiled.mean, scale=am.compiled.scale,
                                                coef=np.full_like(am.compiled.coef, np.nan), intercept=0.0))
    caplog.set_level(logging.WARNING)
    with R.collecting(M.ModelSet((broken,)), {0: "screenshot"}) as col:
        for i in range(3):
            d = R.choose("s5.bold", f"p001-t-x#{i}", "screenshot", [row(stroke_ratio=0.2)], LABELS, 0, 0.7)
            assert d.by == "rule" and d.choice == 0 and d.error == "model_error:not_finite"
            R.commit(d)
        # 形狀不對（binary 給兩列）、參數亂給：一樣回規則
        d = R.choose("s5.bold", "p001-t-y#0", "screenshot", [row(), row()], LABELS, 1, 0.7)
        assert d.by == "rule" and d.choice == 1 and d.error is not None
        d = R.choose("s5.bold", "p001-t-y#1", "screenshot", None, None, 1, 0.7)  # type: ignore[arg-type]
        assert d.by == "rule" and d.choice == 1
    warnings = [r for r in caplog.records if "model_error:not_finite" in r.getMessage()]
    assert len(warnings) == 1  # 同一個（判斷點, 分組, 錯誤）只記一筆事件
    rows = col.rows()
    assert all(r["error"] == "model_error:not_finite" and r["by"] == "rule" for r in rows)


def test_collector_rows_format_and_override():
    with R.collecting(models(), {0: "screenshot"}) as col:
        a = R.choose("s5.bold", "p001-t-a#0", "screenshot", [row(stroke_ratio=0.2, secret=5.0)], LABELS, 0, 0.62)
        b = R.choose("s5.bold", "p001-t-b#1", "screenshot", [row(stroke_ratio=0.01)], LABELS, 0, 0.9)
        c = R.choose("s5.bold", "p002-t-c#0", "screenshot", [row(stroke_ratio=0.3)], LABELS, 0, 0.9)
        f = R.choose("s5.font", "p001-t-a#0", "screenshot", [{"own_score": 0.9}, {"own_score": 0.1}], ["FontA", "FontB"], 0, 0.9)
        for d in (a, b, c, f):
            R.commit(d)
        R.commit(a)  # 同一個單位 commit 兩次：只有一列
        R.override("s5.bold", "p001-t-a#0", "false")
        R.override("s5.font", "p001-t-a#0", "Typed By User")  # 不在候選裡
        R.override("s5.bold", "p009-t-z#0", "true")  # 沒 commit 過：不產生列
        R.note("s7.page_format", "p001", {"pdf": 0.8, "pptx": float("nan"), "docx_flow": None})
    rows = col.rows()
    dec = [r for r in rows if r["type"] == "decision"]
    assert [(r["slot"], r["unit"]) for r in dec] == [("s5.bold", "p001-t-a#0"), ("s5.bold", "p001-t-b#1"), ("s5.bold", "p002-t-c#0"), ("s5.font", "p001-t-a#0")]
    ra = dec[0]
    assert ra["by"] == "user" and ra["final"] == 0 and ra["user"] == "false" and ra["rule"] == {"choice": 0, "conf": 0.62}
    assert ra["model"]["choice"] == 1 and ra["model"]["id"] == stroke_pack()["id"]
    assert set(ra["rows"][0]) == {f.name for f in S.SLOTS["s5.bold"].features}  # 特徵表以外的鍵不寫進追蹤
    assert ra["page"] == 0 and dec[2]["page"] == 1 and ra["schema"] == "1" and ra["group"] == "screenshot"
    assert dec[1]["by"] == "model" and dec[1]["final"] == 0
    rf = dec[3]
    assert rf["by"] == "user" and rf["final"] == -1 and rf["user"] is None  # 不記使用者打的字
    note = [r for r in rows if r["type"] == "note"]
    assert note == [{"kind": "s7.page_format", "page": 0, "type": "note", "unit": "p001", "values": {"pdf": 0.8}}]


def test_trace_roundtrip(tmp_path):
    with R.collecting(models(), {0: "screenshot", 1: "photo"}) as col:
        R.commit(R.choose("s5.bold", "p001-t-a#0", "screenshot", [row(stroke_ratio=0.2)], LABELS, 0, 0.6))
    head = T.header("styled", "abc", "mortise-x", "", True, {1: "photo", 0: "screenshot"})
    p = T.write(tmp_path, "styled", head, col.rows())
    assert p == tmp_path / "decisions" / "styled.jsonl"
    lines = p.read_text(encoding="utf-8").splitlines()
    assert json.loads(lines[0]) == {"format": "mortise.trace/2", "artifact": "styled", "key": "abc", "engine": "mortise-x", "models": "",
                                    "ai": True, "groups": {"0": "screenshot", "1": "photo"}}
    # 寫出來的每一列都跟「鍵排序」的 JSON 完全相同
    for ln in lines:
        assert ln == json.dumps(json.loads(ln), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    h, rows = T.read(tmp_path, "styled")
    assert h["key"] == "abc" and len(rows) == 1 and rows[0]["unit"] == "p001-t-a#0"
    assert T.read(tmp_path, "fidelity") == (None, [])
    assert not list((tmp_path / "decisions").glob(".*.tmp"))  # 沒有留下暫存檔


def test_collectors_are_per_thread():
    """轉檔的兩條工作執行緒各自有自己的收集器（contextvars），互不干擾。"""
    out: dict[str, list] = {}

    def work(name: str, n: int) -> None:
        with R.collecting(M.EMPTY_MODELS, {0: "screenshot"}) as col:
            for i in range(n):
                R.commit(R.choose("s5.bold", f"p001-t-{name}#{i}", "screenshot", [row()], LABELS, 0, 0.5))
        out[name] = col.rows()

    ts = [threading.Thread(target=work, args=(k, n)) for k, n in (("a", 50), ("b", 30))]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert len(out["a"]) == 50 and len(out["b"]) == 30
    assert all("-a#" in r["unit"] for r in out["a"]) and all("-b#" in r["unit"] for r in out["b"])
    assert R.current() is None


def test_evaluate_is_pure_and_matches_choose():
    """離線重放（影子、考卷）用 evaluate()，跟上線的 choose() 給同樣的答案。"""
    ms = models()
    rows = [row(stroke_ratio=0.07)]
    with R.collecting(ms, {}):
        online = R.choose("s5.bold", "u#0", "screenshot", rows, LABELS, 0, 0.5)
    offline = R.evaluate(ms.get("s5.bold", "screenshot"), "s5.bold", "u#0", "screenshot", rows, LABELS, 0, 0.5)
    assert online == offline


@pytest.mark.parametrize("unit,page", [("p001-t-ab#0", 0), ("p012-tb-x#3", 11), ("weird", None)])
def test_page_of(unit, page):
    assert R.page_of(unit) == page


def test_huge_int_feature_is_missing_not_crash():
    """特徵值是大到轉不成浮點數的整數：當缺值，Collector.rows() 不丟例外（審查 F8）。"""
    assert S._number(10 ** 400) is None and R._num(-(10 ** 400)) is None
    assert S.vectorize("s5.bold", row(chars=10 ** 400))[S.columns("s5.bold").index("chars")] == 0.0
    with R.collecting(models(), {0: "screenshot"}) as col:
        d = R.choose("s5.bold", "p001-t-x#0", "screenshot", [row(stroke_ratio=0.2, chars=10 ** 400)], LABELS, 0, 0.7)
        R.commit(d)
        R.note("s7.page_format", "p001", {"pdf": 10 ** 400, "docx_flow": 0.5})
        rows = col.rows()
    dec = [r for r in rows if r["type"] == "decision"][0]
    assert dec["rows"][0]["chars"] is None and dec["rows"][0]["stroke_ratio"] == 0.2
    assert [r["values"] for r in rows if r["type"] == "note"] == [{"docx_flow": 0.5}]


@pytest.mark.parametrize("tau", [None, "high", float("nan")])
def test_broken_hand_built_model_keeps_features(tau):
    """手造的模型（繞過載入檢查）tau 壞掉：回到規則、記 model_error，而且特徵列與候選照樣留著（審查 F10）。"""
    p = stroke_pack()
    am = M.ActiveModel("s5.bold", "screenshot", p["id"], p["sha256"], tau, p, M._compile(p))  # type: ignore[arg-type]
    r = [row(stroke_ratio=0.2)]
    d = R.evaluate(am, "s5.bold", "p001-t-x#0", "screenshot", r, LABELS, 0, 0.7)
    assert d.by == "rule" and d.choice == 0 and (d.error or "").startswith("model_error:")
    assert d.rows == r and d.candidates == LABELS
    # 最外層的保險（組 Decision 本身出錯）也保留特徵
    d2 = R._fallback("s5.bold", "u#0", "screenshot", r, LABELS, 1, 0.5, RuntimeError("x"))
    assert d2.rows == r and d2.candidates == LABELS and d2.choice == 1 and d2.error == "model_error:RuntimeError"
