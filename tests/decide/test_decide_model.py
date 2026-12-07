"""模型包（mortise.model/2）的載入檢查、numpy 推論、範圍保護、判斷指紋與模型清單（規格 2.5、8.1 第 5 項的載入那一半）。

全部用手寫的假模型包，不訓練、不連網。
"""

from __future__ import annotations

import copy
import json
import math

import numpy as np
import pytest

from mortise.decide import model as M
from mortise.decide import slots as S


def seal(pack: dict) -> dict:
    """補上 sha256 與 id（內容改過之後重新封）。"""
    body = {k: v for k, v in pack.items() if k not in ("id", "sha256")}
    sha = M.pack_sha256(body)
    return {**body, "sha256": sha, "id": M.model_id(body["slot"], sha)}


def make_pack(slot: str = "s5.bold", *, algo: str = "logreg", coef: dict | None = None, intercept: float = 0.0, tau: float = 0.5,
              lo: float = -1e6, hi: float = 1e6, calibration: dict | None = None, gbdt: dict | None = None) -> dict:
    cols = list(S.columns(slot))
    n = len(cols)
    w = [0.0] * n
    for name, v in (coef or {}).items():
        w[cols.index(name)] = float(v)
    pack = {
        "format": M.FORMAT, "slot": slot, "schema": S.SLOTS[slot].schema, "kind": S.SLOTS[slot].kind, "group": "screenshot",
        "features": cols, "ranges": {"lo": [lo] * n, "hi": [hi] * n, "margin": 0.1}, "algo": algo,
        "logreg": {"mean": [0.0] * n, "scale": [1.0] * n, "coef": w, "intercept": intercept} if algo == "logreg" else None,
        "gbdt": gbdt if algo == "gbdt" else None, "calibration": calibration or {"type": "none"}, "tau": tau,
    }
    return seal(pack)


def bold_row(**kw) -> dict:
    base = {f.name: 0.0 for f in S.SLOTS["s5.bold"].features}
    base.update(kw)
    return base


# ---------------------------------------------------------------- 登記表


def test_columns_and_vectorize():
    cols = S.columns("s5.bold")
    assert len(cols) == 19  # 16 個基本特徵＋3 個指示欄
    assert cols[:2] == ("stroke_ratio", "stroke_ratio__missing")
    assert len(S.columns("s5.font")) == 14
    v = S.vectorize("s5.bold", {"stroke_ratio": None, "size_px": float("nan"), "group_ratio": 1.2, "chars": True})
    assert v[cols.index("stroke_ratio")] == -1.0 and v[cols.index("stroke_ratio__missing")] == 1.0
    assert v[cols.index("size_px")] == -1.0 and v[cols.index("size_px__missing")] == 1.0
    assert v[cols.index("group_ratio")] == 1.2 and v[cols.index("group_ratio__missing")] == 0.0
    assert v[cols.index("stroke_px")] == -1.0  # 缺值 -1、沒有指示欄
    assert v[cols.index("chars")] == 1.0  # 布林轉 0／1
    assert S.clean_row("s5.bold", {"stroke_ratio": float("inf"), "secret": 3.0}) == {**{f.name: None for f in S.SLOTS["s5.bold"].features}}


def test_group_of_and_register_conflict():
    assert S.group_of("screenshot") == "screenshot"
    assert S.group_of("photo") == "photo"
    assert {S.group_of(t) for t in ("scanned_pdf", "native_pdf", "mixed_pdf")} == {"scanned_pdf"}
    assert S.group_of("something_new") == S.UNKNOWN_GROUP
    S.register(S.SLOTS["s5.bold"])  # 同內容重複登記：沒事
    clone = S.Slot(name="s5.bold", stage=5, kind="binary", schema="2", features=S.SLOTS["s5.bold"].features, labels=S.BINARY_LABELS)
    with pytest.raises(ValueError):
        S.register(clone)
    with pytest.raises(ValueError):
        S.register(S.Slot(name="x.bad", stage=0, kind="binary", schema="1", features=(S.Feature("a"),), labels=("no", "yes")))


# ---------------------------------------------------------------- 雜湊與 id


def test_sha256_and_id_are_content_addressed():
    a = make_pack(coef={"stroke_ratio": 3.0})
    b = make_pack(coef={"stroke_ratio": 3.0})
    c = make_pack(coef={"stroke_ratio": 3.5})
    assert a["sha256"] == b["sha256"] and a["id"] == b["id"]
    assert a["id"] == "s5.bold@" + a["sha256"][:8]
    assert c["id"] != a["id"]
    body = {k: v for k, v in a.items() if k not in ("id", "sha256")}
    want = __import__("hashlib").sha256(json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
    assert a["sha256"] == want
    assert M.load_pack(a) is a


# ---------------------------------------------------------------- 壞模型（每種一個測試）


def test_bad_hash_rejected():
    p = make_pack()
    p["tau"] = 0.9  # 改了內容卻沒有重算雜湊
    with pytest.raises(M.ModelLoadError) as e:
        M.load_pack(p)
    assert e.value.code == "sha256"
    q = make_pack()
    q["id"] = "s5.bold@00000000"
    with pytest.raises(M.ModelLoadError) as e:
        M.load_pack(q)
    assert e.value.code == "sha256"


def test_bad_feature_table_rejected():
    p = make_pack()
    p["features"] = list(reversed(p["features"]))
    with pytest.raises(M.ModelLoadError) as e:
        M.load_pack(seal(p))
    assert e.value.code == "features"
    q = make_pack()
    q["schema"] = "999"
    with pytest.raises(M.ModelLoadError) as e:
        M.load_pack(seal(q))
    assert e.value.code == "schema"
    r = make_pack()
    r["ranges"] = {"lo": [0.0] * 3, "hi": [1.0] * 3, "margin": 0.1}
    with pytest.raises(M.ModelLoadError) as e:
        M.load_pack(seal(r))
    assert e.value.code == "ranges"


def _tree_pack(left, right, feature=None, threshold=None, value=None):
    n = len(left)
    g = {"init": 0.0, "learning_rate": 1.0, "trees": [{
        "feature": feature or [0] + [-1] * (n - 1), "threshold": threshold or [0.1] + [0.0] * (n - 1),
        "left": left, "right": right, "value": value or [0.0] * n}]}
    return make_pack(algo="gbdt", gbdt=g)


def test_tree_node_order_backwards_rejected():
    ok = _tree_pack([1, -1, -1], [2, -1, -1])
    M.load_pack(ok)
    bad = _tree_pack([1, -1, 0], [2, -1, -1], feature=[0, -1, 0], threshold=[0.1, 0.0, 0.2])  # 節點 2 的左子節點是 0：編號倒退（會繞圈）
    with pytest.raises(M.ModelLoadError) as e:
        M.load_pack(bad)
    assert e.value.code == "node_order"


def test_non_finite_rejected(tmp_path):
    p = make_pack()
    p["logreg"]["coef"][0] = float("nan")
    with pytest.raises(M.ModelLoadError) as e:
        M.load_pack(p)
    assert e.value.code == "not_finite"
    # 檔案裡寫成 JSON 的 NaN／Infinity 也一樣
    f = tmp_path / "model.json"
    f.write_text(json.dumps(make_pack()).replace('"intercept": 0.0', '"intercept": Infinity'), encoding="utf-8")
    with pytest.raises(M.ModelLoadError) as e:
        M.load_pack(f)
    assert e.value.code == "not_finite"


def test_other_limits():
    deep_left = list(range(1, 19)) + [-1] * 19
    n = len(deep_left)
    feature = [0] * 18 + [-1] * (n - 18)
    left = [i + 1 if i < 18 else -1 for i in range(n)]
    right = [19 + i if i < 18 else -1 for i in range(n)]
    with pytest.raises(M.ModelLoadError) as e:
        M.load_pack(_tree_pack(left, right, feature=feature, threshold=[0.0] * n, value=[0.0] * n))
    assert e.value.code == "depth"
    many = make_pack(algo="gbdt", gbdt={"init": 0.0, "learning_rate": 0.1, "trees": [
        {"feature": [-1], "threshold": [0.0], "left": [-1], "right": [-1], "value": [0.0]}] * (M.MAX_TREES + 1)})
    with pytest.raises(M.ModelLoadError) as e:
        M.load_pack(many)
    assert e.value.code == "trees"
    p = make_pack()
    p["ranges"]["margin"] = 0.2
    with pytest.raises(M.ModelLoadError) as e:
        M.load_pack(seal(p))
    assert e.value.code == "ranges"
    p = make_pack()
    p["format"] = "mortise.model/1"
    with pytest.raises(M.ModelLoadError) as e:
        M.load_pack(seal(p))
    assert e.value.code == "format"
    p = make_pack()
    p["slot"] = "s9.nothing"
    with pytest.raises(M.ModelLoadError) as e:
        M.load_pack(seal(p))
    assert e.value.code == "slot"
    big = make_pack()
    big["pad"] = "x" * (M.MAX_BYTES + 10)
    with pytest.raises(M.ModelLoadError) as e:
        M.load_pack(big)
    assert e.value.code == "size"


# ---------------------------------------------------------------- 推論


def test_logreg_binary_inference_and_platt():
    p = make_pack(coef={"stroke_ratio": 100.0}, intercept=-5.0, calibration={"type": "platt", "a": 2.0, "b": 1.0})
    am = M.active_model(p, "screenshot")
    X = np.asarray([S.vectorize("s5.bold", bold_row(stroke_ratio=0.03))])
    choice, conf, probs = M.infer(am.compiled, X)
    z = 2.0 * (100.0 * 0.03 - 5.0) + 1.0
    pt = 1 / (1 + math.exp(-z))
    assert choice == (1 if pt > 0.5 else 0) and conf == pytest.approx(max(pt, 1 - pt)) and probs[1] == pytest.approx(pt)


def test_gbdt_inference_float32_and_left_on_equal():
    thr = 0.125  # float32 可以精確表示的門檻（scikit-learn 的門檻也都是 float32 值之間的中點）
    g = {"init": -0.5, "learning_rate": 0.5, "trees": [
        {"feature": [0, -1, -1], "threshold": [thr, 0.0, 0.0], "left": [1, -1, -1], "right": [2, -1, -1], "value": [0.0, -2.0, 4.0]},
        {"feature": [-1], "threshold": [0.0], "left": [-1], "right": [-1], "value": [1.0]},
    ]}
    am = M.active_model(make_pack(algo="gbdt", gbdt=g), "screenshot")

    def raw(x):
        return M._raw(am.compiled, np.asarray([S.vectorize("s5.bold", bold_row(stroke_ratio=x))]))[0]

    assert raw(0.125) == pytest.approx(-0.5 + 0.5 * (-2.0 + 1.0))  # x == threshold → 往左
    assert raw(0.12500000001) == pytest.approx(-0.5 + 0.5 * (-2.0 + 1.0))  # 轉 float32 後等於門檻 → 往左
    assert raw(0.2) == pytest.approx(-0.5 + 0.5 * (4.0 + 1.0))


def test_choose_softmax_confidence():
    p = make_pack("s5.font", coef={"own_score": 4.0})
    am = M.active_model(p, "screenshot")
    rows = [{"own_score": 0.9}, {"own_score": 0.2}, {"own_score": 0.85}]
    X = np.asarray([S.vectorize("s5.font", r) for r in rows])
    choice, conf, probs = M.infer(am.compiled, X)
    e = np.exp(4.0 * np.asarray([0.9, 0.2, 0.85]))
    pr = e / e.sum()
    assert choice == 0 and conf == pytest.approx(pr[0] - pr[2]) and sum(probs) == pytest.approx(1.0)


def test_range_guard_margin():
    p = make_pack(lo=0.0, hi=1.0)
    am = M.active_model(p, "screenshot")
    inside = np.asarray([[1.1] * len(S.columns("s5.bold"))])  # 邊界是 0.1 ×（hi − lo）
    outside = np.asarray([[1.1000001] * len(S.columns("s5.bold"))])
    assert not M.out_of_range(am.compiled, inside)
    assert M.out_of_range(am.compiled, outside)


# ---------------------------------------------------------------- 模型組、指紋、清單


def test_fingerprint_only_for_stage_and_groups():
    p = make_pack()
    ms = M.ModelSet((M.active_model(p, "screenshot"),))
    assert M.fingerprint(M.EMPTY_MODELS, 5, ["screenshot"]) == ""
    assert M.fingerprint(ms, 5, ["photo"]) == ""
    assert M.fingerprint(ms, 7, ["screenshot"]) == ""
    fp = M.fingerprint(ms, 5, ["screenshot", "photo"])
    assert len(fp) == 16
    ms2 = M.ModelSet((M.active_model(p, "screenshot", tau=0.9),))
    assert M.fingerprint(ms2, 5, ["screenshot"]) != fp  # 門檻不同、指紋不同


def _registry(tmp_path, pack, *, group="screenshot", state="live", entry_extra=None):
    reg = tmp_path / "registry"
    mdir = tmp_path / "models" / pack["slot"] / pack["id"]
    mdir.mkdir(parents=True)
    (mdir / "model.json").write_text(json.dumps(pack), encoding="utf-8")
    reg.mkdir()
    entry = {"model": pack["id"], "sha256": pack["sha256"], "tau": 0.6, "state": state, **(entry_extra or {})}
    f = reg / "active.json"
    f.write_text(json.dumps({"format": M.ACTIVE_FORMAT, "slots": {pack["slot"]: {group: entry}}}), encoding="utf-8")
    return f


def test_load_models_file_and_pins(tmp_path):
    assert M.load_models_file(None) is M.EMPTY_MODELS
    assert M.load_models_file("none") is M.EMPTY_MODELS
    p = make_pack()
    f = _registry(tmp_path, p)
    ms = M.load_models_file(f)
    assert ms.entries() == [("s5.bold", "screenshot", p["id"], p["sha256"], 0.6)]
    pins = {"s5.bold": {"screenshot": {"model": p["id"], "sha256": p["sha256"], "tau": 0.7}}}
    ms2 = M.model_set_from_pins(pins, tmp_path / "models")
    assert ms2.get("s5.bold", "screenshot").tau == 0.7
    assert not M.model_set_from_pins(pins, tmp_path / "models", skip=lambda s, g, m: True)
    with pytest.raises(ValueError):
        M.load_models_file(tmp_path / "missing.json")


def test_suspended_entries_skipped(tmp_path):
    p = make_pack()
    f = _registry(tmp_path, p, state="suspended")
    errors = []
    assert not M.load_models_file(f, on_error=lambda *a: errors.append(a))
    assert errors == []


@pytest.mark.parametrize("breakage,code", [
    ("hash", "sha256"), ("features", "features"), ("node_order", "node_order"), ("not_finite", "not_finite"),
])
def test_bad_model_in_list_is_skipped_with_one_event(tmp_path, breakage, code):
    """壞模型放進清單：那一格不用（等於只用規則），而且只記一筆事件（代碼固定）。"""
    if breakage == "node_order":
        p = _tree_pack([1, -1, 0], [2, -1, -1], feature=[0, -1, 0], threshold=[0.1, 0.0, 0.2])
    else:
        p = make_pack(coef={"stroke_ratio": 1.0})
    text = json.dumps(p)
    if breakage == "hash":
        q = copy.deepcopy(p)
        q["tau"] = 0.99
        text = json.dumps(q)
    elif breakage == "features":
        q = copy.deepcopy(p)
        q["features"][0], q["features"][1] = q["features"][1], q["features"][0]
        text = json.dumps(seal(q))
    elif breakage == "not_finite":
        text = text.replace('"intercept": 0.0', '"intercept": NaN')
    f = _registry(tmp_path, p)
    (tmp_path / "models" / p["slot"] / p["id"] / "model.json").write_text(text, encoding="utf-8")
    events = []
    ms = M.load_models_file(f, on_error=lambda slot, group, c: events.append((slot, group, c)))
    assert not ms
    assert events == [("s5.bold", "screenshot", code)]


# ---------------------------------------------------------------- 一項壞掉不拖垮整份清單（審查 F1）


def _two_entry_list(tmp_path, bad_text: str, bad_extra: dict) -> tuple:
    """清單裡兩項：photo 那一項壞掉、screenshot 那一項是好的。回傳（清單檔, 釘選資料夾, 壞那一項的 id）。"""
    good = make_pack()
    (tmp_path / "ok").mkdir()
    (tmp_path / "ok" / "model.json").write_text(json.dumps(good), encoding="utf-8")
    (tmp_path / "bad").mkdir()
    (tmp_path / "bad" / "model.json").write_text(bad_text, encoding="utf-8")
    f = tmp_path / "active.json"
    f.write_text(json.dumps({"format": M.ACTIVE_FORMAT, "slots": {"s5.bold": {
        "photo": {"path": "bad/model.json", **bad_extra}, "screenshot": {"path": "ok/model.json"}}}}), encoding="utf-8")
    try:
        bad_id = str(json.loads(bad_text)["id"])
    except Exception:  # noqa: BLE001
        bad_id = "bad"
    root = tmp_path / "pins"
    for mid, text in ((bad_id, bad_text), (good["id"], json.dumps(good))):
        (root / "s5.bold" / mid).mkdir(parents=True, exist_ok=True)
        (root / "s5.bold" / mid / "model.json").write_text(text, encoding="utf-8")
    pins = {"s5.bold": {"photo": {"model": bad_id, **bad_extra}, "screenshot": {"model": good["id"]}}}
    return f, root, pins, good


def _huge_int_pack_text() -> str:
    p = make_pack()
    q = {k: v for k, v in p.items() if k not in ("id", "sha256")}
    q["ranges"] = {**q["ranges"], "lo": [-(10 ** 400)] + q["ranges"]["lo"][1:]}
    return json.dumps(seal(q))


@pytest.mark.parametrize("case", ["tau_string", "tau_list", "tau_bool", "huge_int", "deep_nesting"])
def test_one_bad_entry_does_not_sink_the_list(tmp_path, case):
    """模型清單（或 job.json 的釘選）裡一項壞掉：只略過那一項並記一筆 format 事件，好的那一項照用。
    以前 tau 是字串、清單，或模型包裡有大到轉不成浮點數的整數、巢狀太深時，例外會漏出去，連好的那一項也沒了。"""
    good_text = json.dumps(make_pack())
    text, extra = {
        "tau_string": (good_text, {"tau": "high"}),
        "tau_list": (good_text, {"tau": [0.5]}),
        "tau_bool": (good_text, {"tau": True}),
        "huge_int": (_huge_int_pack_text(), {}),
        "deep_nesting": ('{"a":' * 100000 + "1" + "}" * 100000, {}),
    }[case]
    f, root, pins, good = _two_entry_list(tmp_path, text, extra)
    events = []
    ms = M.load_models_file(f, on_error=lambda s, g, c: events.append((s, g, c)))
    assert [(e[0], e[1]) for e in ms.entries()] == [("s5.bold", "screenshot")]
    assert len(events) == 1 and events[0][:2] == ("s5.bold", "photo") and events[0][2] in ("format", "not_finite")
    events.clear()
    ms2 = M.model_set_from_pins(pins, root, on_error=lambda s, g, c: events.append((s, g, c)))
    assert [(e[0], e[1]) for e in ms2.entries()] == [("s5.bold", "screenshot")]
    assert len(events) == 1 and events[0][:2] == ("s5.bold", "photo")


def test_load_pack_only_raises_model_load_error(tmp_path):
    """load_pack() 對任何壞內容只丟 ModelLoadError（巢狀太深、巨大整數放在各處）。"""
    deep: dict = {}
    cur = deep
    for _ in range(5000):
        cur["a"] = {}
        cur = cur["a"]
    with pytest.raises(M.ModelLoadError):
        M.load_pack(deep)
    for where in ("tau", "intercept"):
        p = make_pack()
        q = {k: v for k, v in p.items() if k not in ("id", "sha256")}
        if where == "tau":
            q["tau"] = 10 ** 400
        else:
            q["logreg"] = {**q["logreg"], "intercept": -(10 ** 400)}
        with pytest.raises(M.ModelLoadError) as e:
            M.load_pack(seal(q))
        assert e.value.code == "not_finite"
    f = tmp_path / "deep.json"
    f.write_text('[' * 100000 + ']' * 100000, encoding="utf-8")
    with pytest.raises(M.ModelLoadError):
        M.load_pack(f)
    with pytest.raises(M.ModelLoadError):
        M.active_model(make_pack(), "screenshot", tau="0.5")  # type: ignore[arg-type]


def test_bad_pins_type_is_empty(tmp_path):
    assert not M.model_set_from_pins(["not", "a", "dict"], tmp_path)  # type: ignore[arg-type]
    f = tmp_path / "active.json"
    f.write_text(json.dumps({"format": M.ACTIVE_FORMAT, "slots": [1, 2]}), encoding="utf-8")
    with pytest.raises(ValueError):
        M.load_models_file(f)  # 清單檔本身格式不對：照文件丟 ValueError（不是 AttributeError）
