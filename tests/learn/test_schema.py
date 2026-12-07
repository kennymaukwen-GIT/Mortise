"""檔案格式：帳本類的列多一個鍵就拒收；每一個字串欄位都有固定格式（掃欄位證明），放不進文件上的字、檔名、原始字型名稱。"""

from __future__ import annotations

import types
import typing
from typing import Annotated, Any, Literal, Union, get_args, get_origin

import pytest
from pydantic import BaseModel

from mortise.decide import model as M
from mortise.decide import slots as S
from mortise.learn import schema as SC

# 帳本、墓碑、群組索引、健康計數：這些檔在學習資料夾裡留最久、最可能被搜尋，字串欄位一律要有格式
LEDGER_MODELS = [SC.DecisionRow, SC.AnswerRow, SC.HealthRow, SC.TombstoneRow, SC.GroupIndexRow, SC.BusyState,
                 SC.HistoryRow, SC.RevokedFile, SC.CostRow]
# 例外：候選與答案的標籤（binary 的 "false"/"true"，或本機字型庫的正規化名稱）——用 check_label 驗，見下面的行為測試
LABEL_FIELDS = {("DecisionRow", "candidates"), ("AnswerRow", "answer")}


def _leaves(tp: Any, meta: tuple = ()):
    origin = get_origin(tp)
    if origin is Annotated:
        base, *m = get_args(tp)
        yield from _leaves(base, meta + tuple(m))
    elif origin is Literal:
        yield ("literal", tp, meta)
    elif origin in (Union, types.UnionType):
        for a in get_args(tp):
            yield from _leaves(a, meta)
    elif origin in (list, tuple, set, frozenset):
        for a in get_args(tp):
            if a is not Ellipsis:
                yield from _leaves(a, ())
    elif origin is dict:
        k, v = get_args(tp)
        yield from _leaves(k, ())
        yield from _leaves(v, ())
    elif isinstance(tp, type) and issubclass(tp, BaseModel):
        yield ("model", tp, meta)
    else:
        yield ("leaf", tp, meta)


def _has_pattern(meta: tuple) -> bool:
    return any(getattr(m, "pattern", None) for m in meta)


def _str_fields(cls: type[BaseModel], seen: set) -> list[tuple[str, str, bool]]:
    """(模型, 欄位, 有沒有格式) for 每一個字串葉子；遞迴進巢狀模型。"""
    if cls in seen:
        return []
    seen.add(cls)
    out = []
    for name, f in cls.model_fields.items():
        tp = f.annotation
        for kind, leaf, meta in _leaves(tp, tuple(f.metadata)):
            if kind == "model":
                out.extend(_str_fields(leaf, seen))
            elif kind == "leaf" and leaf is str:
                out.append((cls.__name__, name, _has_pattern(meta)))
            elif kind == "leaf" and leaf is Any:
                out.append((cls.__name__, name, False))
    return out


def test_every_string_field_in_ledger_files_has_a_fixed_format():
    seen: set = set()
    rows = []
    for cls in LEDGER_MODELS:
        rows.extend(_str_fields(cls, seen))
    assert len(rows) > 30  # 真的掃到了
    free = sorted({(c, n) for c, n, ok in rows if not ok} - LABEL_FIELDS)
    assert free == [], f"這些字串欄位沒有固定格式，可能塞進文件文字或檔名：{free}"


def test_ledger_models_forbid_extra_keys():
    seen: set = set()
    for cls in LEDGER_MODELS:
        _str_fields(cls, seen)
    for cls in seen:
        if cls.__name__ in ("ActiveEntry", "Trained"):
            continue
        assert cls.model_config.get("extra") == "forbid", cls.__name__


# ---------------------------------------------------------------- 行為


def decision(**kw) -> dict:
    base = {
        "v": 2, "t": "2026-12-07T03:12:45Z", "job": "20261207-a1b2c3d4e5f6", "doc": "0123456789abcdef", "cgroup": "fedcba9876543210",
        "page": 0, "group": "screenshot", "slot": "s5.bold", "schema": "1", "unit": "p001-t-3fa9c2e1#0",
        "rows": [{"stroke_ratio": 0.12, "size_px": 14.0}], "candidates": ["false", "true"],
        "rule": {"choice": 1, "conf": 0.7}, "model": None, "ood": False, "final": 1, "by": "rule", "ai": False,
        "engine": "mortise-0.9.0+s1v3.s2v5-cfgabc12345-ocr1a2b3c-uvnone-src0a1b2c3d", "key": "0a1b2c3d4e5f",
    }
    base.update(kw)
    return base


def answer(**kw) -> dict:
    base = {"v": 2, "t": "2026-12-07T03:12:45Z", "job": "20261207-a1b2c3d4e5f6", "doc": "0123456789abcdef",
            "cgroup": "fedcba9876543210", "page": 0, "slot": "s5.bold", "unit": "p001-t-3fa9c2e1#0", "answer": "true",
            "grade": "gold", "source": "user_correction", "action": "c-0001", "status": "ok", "weight": 1.0}
    base.update(kw)
    return base


def test_decision_row_roundtrip():
    out = SC.validate_ledger_row("decisions", decision())
    assert out["schema"] == "1" and "schema_" not in out
    assert out["error"] is None


@pytest.mark.parametrize("bad", [
    {"text": "這是文件上的一行字"},
    {"filename": "report.pdf"},
    {"comment": "x"},
    {"job": "我的報告.pdf"},
    {"job": "../../etc"},
    {"doc": "a" * 64},
    {"unit": "第一段"},
    {"engine": "whatever"},
    {"candidates": ["ABCDEF+SomeFont-Bold", "true"]},
    {"candidates": ["SomeFont.ttf", "true"]},
    {"candidates": ["/Users/me/Library/Fonts/x", "true"]},
    {"candidates": ["line\nbreak", "true"]},
    {"rows": [{"stroke_ratio": 0.1, "secret_text": 1.0}]},
    {"rows": [{"stroke_ratio": float("nan")}]},
    {"final": 5},
    {"model": {"id": "s5.font@0123abcd", "choice": 1, "conf": 0.9}},
    {"error": "model_error: 這裡不能寫字"},
    {"by": "claude"},
])
def test_decision_row_rejects(bad):
    with pytest.raises(ValueError):
        SC.validate_ledger_row("decisions", decision(**bad))


def test_answer_grade_source_combinations():
    assert SC.validate_ledger_row("answers", answer())["grade"] == "gold"
    SC.validate_ledger_row("answers", answer(grade="silver", source="auditor:opus-5.5-v1", action=None))
    SC.validate_ledger_row("answers", answer(grade="gold_synth", source="synthetic", action=None))
    SC.validate_ledger_row("answers", answer(source="quick_label", action="q-12", random={"p": 0.25}))
    for bad in (dict(grade="gold", source="synthetic"), dict(grade="silver", source="user_correction"),
                dict(action=None), dict(random={"p": 0.5}), dict(answer="ABCDEF+Foo"), dict(weight=99),
                dict(source="auditor:../../x"), dict(note="hi")):
        with pytest.raises(ValueError):
            SC.validate_ledger_row("answers", answer(**bad))


def test_events_have_no_text():
    ok = SC.validate_ledger_row("events", {"t": "2026-12-07T03:12:45Z", "kind": "promoted", "slot": "s5.bold", "n": 3})
    assert ok["kind"] == "promoted"
    for bad in ({"job": "20261207-a1b2c3d4e5f6"}, {"doc_id": "x"}, {"text": "hi"}, {"nested": {"filename": "a.pdf"}},
                {"note": "x" * 300}, {"v2": float("inf")},
                # 審查 F6：工作 id 放在沒被禁的鍵、巢狀清單、句子中間、或當成鍵名，都要擋下（刪除時才找得乾淨）
                {"note": "20261207-91a9bf4a1c8d"}, {"detail": {"jobs": ["20261207-91a9bf4a1c8d"]}},
                {"note": "重跑 20261207-91a9bf4a1c8d 失敗"}, {"by_job": {"20261207-91a9bf4a1c8d": 1}}):
        with pytest.raises(ValueError):
            SC.validate_ledger_row("events", {"t": "2026-12-07T03:12:45Z", "kind": "x", **bad})
    n = SC.validate_ledger_row("events", {"t": "2026-12-07T03:12:45Z", "kind": "notice", "code": "promoted",
                                          "params": {"model": "s5.bold@3f9a1c2e", "n": 20}})
    assert n["read"] is False
    with pytest.raises(ValueError):
        SC.validate_ledger_row("events", {"t": "2026-12-07T03:12:45Z", "kind": "notice", "code": "promoted",
                                          "params": {"msg": "任何自由文字"}})
    with pytest.raises(ValueError):  # 通知的填空值也不能是工作編號
        SC.validate_ledger_row("events", {"t": "2026-12-07T03:12:45Z", "kind": "notice", "code": "promoted",
                                          "params": {"x": "20261207-91a9bf4a1c8d"}})
    with pytest.raises(ValueError):  # 影子列的自由欄位一樣
        SC.validate_ledger_row("shadow", {"t": "2026-12-07T03:12:45Z", "job": "20261207-a1b2c3d4e5f6",
                                          "also": "20261207-91a9bf4a1c8d"})
    # 加鹽的雜湊、模型 id、64 碼的雜湊、日期與時間照常可以寫
    ok2 = SC.validate_ledger_row("events", {"t": "2026-12-07T03:12:45Z", "kind": "gate", "job_hash": "0123456789abcdef",
                                            "model": "s5.bold@3f9a1c2e", "pack_sha256": "a" * 64, "day": "2026-12-07",
                                            "run": "20261207-0100", "n": {"20261207": 3}})
    assert ok2["job_hash"] == "0123456789abcdef"


def test_health_row_has_no_job():
    SC.validate_ledger_row("health", {"date": "2026-12-07", "slot": "s5.bold", "group": "photo", "model": None, "jobs": 1})
    with pytest.raises(ValueError):
        SC.validate_ledger_row("health", {"date": "2026-12-07", "slot": "s5.bold", "group": "photo", "job": "20261207-a1b2c3d4e5f6"})
    with pytest.raises(ValueError):
        SC.validate_ledger_row("health", {"date": "2026-12-07", "slot": "s5.bold", "group": "photo", "units": -1})


def test_tombstone_and_group_rows_only_take_hashes():
    SC.TombstoneRow(t="2026-12-07T03:12:45Z", op="add", job="0123456789abcdef", doc=None, reason="delete")
    with pytest.raises(ValueError):
        SC.TombstoneRow(t="2026-12-07T03:12:45Z", op="add", job="20261207-a1b2c3d4e5f6", reason="delete")
    SC.GroupIndexRow(t="2026-12-07T03:12:45Z", job="0123456789abcdef", doc="0123456789abcdef", dh=[1, 2], mh=[])
    with pytest.raises(ValueError):
        SC.GroupIndexRow(t="2026-12-07T03:12:45Z", job="0123456789abcdef", doc="0123456789abcdef", mh=[1, 2, 3])


def test_model_pack_schema_accepts_a1_packs():
    cols = list(S.columns("s5.bold"))
    n = len(cols)
    body = {"format": M.FORMAT, "slot": "s5.bold", "schema": S.SLOTS["s5.bold"].schema, "kind": "binary", "group": "screenshot",
            "features": cols, "ranges": {"lo": [0.0] * n, "hi": [1.0] * n, "margin": 0.1}, "algo": "logreg",
            "logreg": {"mean": [0.0] * n, "scale": [1.0] * n, "coef": [0.0] * n, "intercept": 0.0}, "gbdt": None,
            "calibration": {"type": "none"}, "tau": 0.8,
            "upstream": {"stages": {"1": "3", "2": "5", "3": "9", "4": "2", "5": "7"}, "cfg": "c", "ocr": "o", "uv": "none",
                         "fonts": "f", "canary": "k", "code": "x"},
            "trained": {"at": "2026-12-07T03:12:45Z", "backend": "numpy-logreg/1", "seed": 7, "rows": 10, "docs": 2}}
    sha = M.pack_sha256(body)
    pack = {**body, "sha256": sha, "id": M.model_id("s5.bold", sha)}
    M.load_pack(pack)  # A1 的載入檢查
    SC.ModelPack.model_validate(pack)


def test_job_consent_lan_cannot_have_cloud():
    SC.JobConsent(learn=True, origin="lan")
    with pytest.raises(ValueError):
        SC.JobConsent(learn=True, cloud=True, origin="lan")


def test_active_file_ids_must_match_slot():
    sha = "a" * 64
    SC.ActiveFile.model_validate({"slots": {"s5.bold": {"screenshot": {"model": "s5.bold@aaaaaaaa", "sha256": sha, "tau": 0.8,
                                                                        "state": "watch"}, "photo": None}}})
    with pytest.raises(ValueError):
        SC.ActiveFile.model_validate({"slots": {"s5.bold": {"screenshot": {"model": "s5.font@aaaaaaaa", "sha256": sha, "tau": 0.8,
                                                                            "state": "watch"}}}})
    with pytest.raises(ValueError):
        SC.ActiveFile.model_validate({"slots": {}, "extra": 1})


def test_check_label():
    for ok in ("false", "true", "Noto Sans CJK TC", "思源黑體"):
        assert SC.check_label(ok) == ok
    for bad in ("", " x", "a" * 65, "ABCDEF+Arial", "Arial.TTF", "C:\\Windows\\Fonts", "a\tb"):
        with pytest.raises(ValueError):
            SC.check_label(bad)


def test_typing_helpers_cover_union_syntax():
    # 掃描函式本身：新式 X | None 也要能展開
    leaves = list(_leaves(typing.Optional[SC.Hex16]))
    assert any(k == "leaf" and t is str and _has_pattern(m) for k, t, m in leaves)
