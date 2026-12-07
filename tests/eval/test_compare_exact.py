"""成績單的逐題逐項比較（compare --exact／--no-regress）、內容指標白名單、機器指紋與「考卷不用 Claude」的預設。

全部用小的假成績單（JSON），不跑流水線。"""

from __future__ import annotations

import copy
import getpass
import json
import os
import socket
from pathlib import Path

import pytest

from mortise.eval import machine as MACH
from mortise.eval import scorecard as S


def _fp(**over) -> dict:
    """假的機器指紋（欄位與 machine.fingerprint() 相同；hash 依內容重算）。"""
    fp = {"format": MACH.FORMAT, "system": "Linux", "arch": "x86_64", "os": "測試發行版 1.0", "libc": "glibc 2.39",
          "cpu": {"model": "測試處理器", "cores": 4, "flags": "0123abcd"}, "python": "3.13.0 (CPython)",
          "packages": {"numpy": "2.0.0", "onnxruntime": "1.20.0"}, "blas": "openblas 0.3", "libreoffice": "LibreOffice 1.0",
          "fonts": {"count": 3, "hash": "aaaaaaaaaaaa"}}
    fp.update(over)
    fp["hash"] = MACH.fingerprint_hash(fp)
    return fp


def _card(evals: list[tuple[str, str, dict]], fp: dict | None = None, errors: list | None = None, version: str = "v1") -> dict:
    ev = [{"key": f"{s}|{v}", "sample": s, "group": "g", "variant": v, "category": S.category(v), "pages": 1, "seconds": 3.0, "metrics": dict(m)}
          for s, v, m in evals]
    card = {"schema": S.SCHEMA, "engine": {"version": version, "name": "測試-00", "components": {}}, "suite": "quick", "seed": 0,
            "outputs": ["pdf"], "evaluations": ev, "errors": errors or [], "ai": {"pipeline_ai": "off"}}
    card["machine"] = {"cpus": 4, "jobs": 2, "load_at_start": 0.5}
    if fp is not None:
        card["machine"]["fingerprint"] = fp
    return card


BASE = [("a.pdf", "screenshot", {"page_cer": 0.05, "e2e_score": 0.80, "fmt_pdf": 0.9, "seconds_per_page": 10.0, "quad_ms": 12.0}),
        ("a.pdf", "photo", {"page_cer": 0.10, "e2e_score": 0.60, "quad_success": 1.0, "seconds_per_page": 20.0}),
        ("b.pdf", "native", {"e2e_score": 0.95, "fmt_pdf": 0.97, "seconds_per_page": 5.0})]


def _write(tmp_path: Path, name: str, card: dict) -> str:
    p = tmp_path / name
    p.write_text(json.dumps(card, ensure_ascii=False), encoding="utf-8")
    return str(p)


def _cli(tmp_path: Path, old: dict, new: dict, *flags: str) -> int:
    return S.main_cli(["compare", _write(tmp_path, "old.json", old), _write(tmp_path, "new.json", new), *flags], lambda s: None)


def _set(card: dict, key: str, metric: str, value) -> dict:
    c = copy.deepcopy(card)
    ev = next(e for e in c["evaluations"] if e["key"] == key)
    if value is None:
        ev["metrics"].pop(metric, None)
    else:
        ev["metrics"][metric] = value
    return c


# ====================================================================== 白名單


def test_content_metrics_whitelist_excludes_timing():
    assert "seconds_per_page" not in S.CONTENT_METRICS and "quad_ms" not in S.CONTENT_METRICS
    for k, info in S.SC_METRICS.items():
        assert (k in S.CONTENT_METRICS) == (info.unit not in S.TIMING_UNITS), k
    assert {"page_cer", "e2e_score", "fmt_pdf", "quad_success", "bold_accuracy", "font_top1", "composite"} <= S.CONTENT_METRICS


# ====================================================================== --exact


def test_exact_identical_is_zero(tmp_path):
    fp = _fp()
    a = _card(BASE, fp)
    assert _cli(tmp_path, a, copy.deepcopy(a), "--exact") == 0
    res = S.compare(a, a, exact=True)
    assert res["exact"]["ok"] and res["exact"]["compared"] == 8 and res["machine"]["same"] is True
    assert res["exact"]["not_compared"] == ["quad_ms", "seconds_per_page"]
    text = S.render_compare(res)
    assert "逐題逐項：全部相同" in text and "同一台機器" in text


def test_exact_content_metric_off_by_1e6_fails(tmp_path):
    a = _card(BASE, _fp())
    b = _set(a, "a.pdf|photo", "e2e_score", 0.60 + 1e-6)  # 進步也不行：--exact 要恰好相同
    assert _cli(tmp_path, a, b, "--exact") == 1
    assert _cli(tmp_path, a, b) == 0  # 一般的 compare（平均、門檻）照舊放行：行為不變
    diffs = S.compare(a, b, exact=True)["exact"]["differences"]
    assert [(d["key"], d["metric"], d["kind"]) for d in diffs] == [("a.pdf|photo", "e2e_score", "changed")]
    assert abs(diffs[0]["delta"] - 1e-6) < 1e-12
    md = tmp_path / "cmp.md"
    assert S.main_cli(["compare", _write(tmp_path, "o.json", a), _write(tmp_path, "n.json", b), "--exact", "--md", str(md)], lambda s: None) == 1
    assert "a.pdf|photo | e2e_score" in md.read_text(encoding="utf-8") and "不通過" in md.read_text(encoding="utf-8")


def test_exact_ignores_timing_and_float_noise(tmp_path):
    a = _card(BASE, _fp())
    b = _set(a, "a.pdf|screenshot", "seconds_per_page", 99.0)
    b = _set(b, "a.pdf|screenshot", "quad_ms", 1.0)
    b = _set(b, "b.pdf|native", "seconds_per_page", 0.1)
    b["evaluations"][0]["seconds"] = 123.0
    assert _cli(tmp_path, a, b, "--exact") == 0
    c = _set(a, "a.pdf|screenshot", "page_cer", 0.05 + 1e-12)  # 1e-9 以內的浮點誤差
    assert _cli(tmp_path, a, c, "--exact") == 0


def test_exact_missing_extra_items_metrics_and_errors(tmp_path):
    a = _card(BASE, _fp())
    fewer = copy.deepcopy(a)
    fewer["evaluations"] = fewer["evaluations"][:2]
    assert _cli(tmp_path, a, fewer, "--exact") == 1  # 缺題
    assert _cli(tmp_path, fewer, a, "--exact") == 1  # 多題
    assert _cli(tmp_path, fewer, a, "--exact", "--allow-missing") == 1  # --allow-missing 不影響逐項比較
    assert _cli(tmp_path, a, _set(a, "b.pdf|native", "fmt_pdf", None), "--exact") == 1  # 缺指標
    assert _cli(tmp_path, a, _set(a, "b.pdf|native", "page_cer", 0.0), "--exact") == 1  # 多了指標
    nan = _set(_set(a, "b.pdf|native", "page_cer", float("nan")), "b.pdf|native", "page_cer", None)
    assert _cli(tmp_path, a, nan, "--exact") == 0  # 兩邊都沒有：不算
    err = copy.deepcopy(a)
    err["errors"] = [{"sample": "a.pdf", "where": "synth_photo", "error": "ValueError: x"}]
    kinds = [d["kind"] for d in S.compare(a, err, exact=True)["exact"]["differences"]]
    assert kinds == ["new_error"] and _cli(tmp_path, a, err, "--exact") == 1
    assert [d["kind"] for d in S.compare(err, a, exact=True)["exact"]["differences"]] == ["gone_error"]
    assert _cli(tmp_path, err, a, "--no-regress") == 0  # 錯誤不見了不是退步


# ====================================================================== 機器指紋


def test_machine_fingerprint_differs_exit_3(tmp_path):
    a = _card(BASE, _fp())
    b = copy.deepcopy(a)
    b["machine"]["fingerprint"] = _fp(packages={"numpy": "2.1.0", "onnxruntime": "1.20.0"})
    assert _cli(tmp_path, a, b) == 3  # 一般的 compare 也是：不同機器的數字不可以比
    assert _cli(tmp_path, a, b, "--exact") == 3
    assert _cli(tmp_path, a, b, "--no-regress", "--gate", "page_cer=off") == 3
    res = S.compare(a, b)
    assert res["machine"]["same"] is False and any("numpy" in n for n in res["machine"]["notes"])
    assert "機器指紋不同" in S.render_compare(res)
    # 只差在 load、jobs 這類不是指紋的欄位：同一台機器
    c = copy.deepcopy(a)
    c["machine"]["load_at_start"] = 3.0
    c["machine"]["jobs"] = 1
    assert _cli(tmp_path, a, c, "--exact") == 0
    # 較早的成績單沒有指紋：一般的 compare 照舊（只提醒）；逐項比較不可比
    old = _card(BASE)
    assert _cli(tmp_path, old, a) == 0
    assert _cli(tmp_path, old, a, "--exact") == 3
    assert S.compare(old, a)["machine"]["same"] is None


def test_exam_differs_exit_3_only_for_exact_and_no_regress(tmp_path):
    """規格 3.1：考卷指紋不同 → 不可比。逐題逐項的比法回 3；一般的 compare 照舊只警告（既有的行為）。"""
    a = _card(BASE, _fp())
    a["exam"] = {"hash": "11112222", "code": {n: "0" * 64 for n in S.EXAM_CODE}, "files": {"a.pdf": "a" * 64}}
    b = copy.deepcopy(a)
    assert _cli(tmp_path, a, b, "--exact") == 0
    b["exam"]["code"]["scorecard.py"] = "1" * 64
    b["exam"]["hash"] = "33334444"
    assert _cli(tmp_path, a, b) == 0  # 一般的 compare：只警告
    assert _cli(tmp_path, a, b, "--strict-exam") == 3
    assert _cli(tmp_path, a, b, "--exact") == 3
    assert _cli(tmp_path, a, b, "--no-regress", "--gate", "page_cer=off") == 3
    # 一份沒記考卷指紋（較早的成績單）：無法確認，不算「不同」
    c = copy.deepcopy(b)
    del c["exam"]
    assert _cli(tmp_path, a, c, "--exact") == 0


def test_machine_hash_is_recomputed_from_recorded_fields(tmp_path, monkeypatch):
    """比的是「用記下的欄位重算」的雜湊：存的 hash 過時或算法改了，已存的基準照新規則比，不用重跑。"""
    a = _card(BASE, {**_fp(), "ocr": "bbb248", "uv": "uv753d"})
    b = copy.deepcopy(a)
    b["machine"]["fingerprint"]["hash"] = "000000000000"  # 存的 hash 不同、欄位相同 → 同一台機器
    assert _cli(tmp_path, a, b, "--exact") == 0
    # -ocr、-uv 目前只記不比（換文字辨識模型是引擎變了，不是機器變了）
    c = copy.deepcopy(a)
    c["machine"]["fingerprint"]["ocr"] = "ccc111"
    assert _cli(tmp_path, a, c, "--exact") == 0
    # 若決定把它們算進雜湊（規格 3.1 的字面），只要改 _HASHED；已存的成績單有記這兩欄，立刻照新規則比
    monkeypatch.setattr(MACH, "_HASHED", MACH._HASHED + ("ocr", "uv"))
    assert _cli(tmp_path, a, b, "--exact") == 0
    assert _cli(tmp_path, a, c, "--exact") == 3
    assert any("文字辨識模型" in n for n in S.compare(a, c)["machine"]["notes"])


def test_real_fingerprint_has_no_host_or_user_names():
    fp = MACH.fingerprint(refresh=True, libreoffice=lambda: "LibreOffice 測試")
    assert fp["hash"] == MACH.fingerprint_hash(fp) and len(fp["hash"]) == 12
    assert fp["cpu"]["cores"] == os.cpu_count() and fp["packages"]["numpy"]
    assert fp["fonts"]["hash"] is None or len(fp["fonts"]["hash"]) == 12
    blob = json.dumps(fp, ensure_ascii=False)
    host = socket.gethostname()
    if len(host) >= 3:
        assert host not in blob
    try:
        user = getpass.getuser()
    except Exception:  # noqa: BLE001
        user = ""
    if len(user) >= 3:
        assert user not in blob
    assert str(Path.home()) not in blob and "/" not in json.dumps(fp["fonts"])  # 沒有路徑
    assert MACH.diff(fp, copy.deepcopy(fp)) == []
    other = copy.deepcopy(fp)
    other["cpu"]["cores"] = (fp["cpu"]["cores"] or 1) + 1
    other["hash"] = MACH.fingerprint_hash(other)
    assert other["hash"] != fp["hash"] and any("核心數" in n for n in MACH.diff(fp, other))
    assert "指紋" in MACH.summary(fp)
    MACH.fingerprint(refresh=True)  # 不留下測試用的 LibreOffice 版本在快取裡


# ====================================================================== --no-regress


def test_no_regress_semantics(tmp_path):
    a = _card(BASE, _fp())
    better = _set(_set(a, "a.pdf|photo", "e2e_score", 0.7), "a.pdf|screenshot", "page_cer", 0.01)  # ↑ 越高越好變高、↓ 越低越好變低
    assert _cli(tmp_path, a, better, "--no-regress") == 0
    assert _cli(tmp_path, a, better, "--exact") == 1  # 進步也不是「恰好相同」
    worse_up = _set(a, "a.pdf|photo", "e2e_score", 0.60 - 1e-6)
    assert _cli(tmp_path, a, worse_up, "--no-regress") == 1
    worse_down = _set(a, "a.pdf|screenshot", "page_cer", 0.05 + 1e-6)
    assert _cli(tmp_path, a, worse_down, "--no-regress") == 1
    d = S.compare(a, worse_down, no_regress=True)["exact"]["differences"]
    assert [(x["key"], x["metric"], x["kind"]) for x in d] == [("a.pdf|screenshot", "page_cer", "worse")]
    assert _cli(tmp_path, a, _set(a, "a.pdf|photo", "seconds_per_page", 999.0), "--no-regress") == 0  # 時間不比
    assert _cli(tmp_path, a, _set(a, "a.pdf|photo", "quad_success", None), "--no-regress") == 1  # 舊的有、新的沒有
    assert _cli(tmp_path, a, _set(a, "b.pdf|native", "page_cer", 0.0), "--no-regress") == 0  # 新的多了指標：可以
    fewer = copy.deepcopy(a)
    fewer["evaluations"] = fewer["evaluations"][:2]
    assert _cli(tmp_path, a, fewer, "--no-regress") == 1  # 缺題
    assert _cli(tmp_path, fewer, a, "--no-regress") == 0  # 新的多做的題目不算退步
    # 逐題比、不取平均：一題進步、一題退步，平均不變也要擋
    mixed = _set(_set(a, "a.pdf|screenshot", "e2e_score", 0.85), "a.pdf|photo", "e2e_score", 0.55)
    assert _cli(tmp_path, a, mixed, "--no-regress") == 1


def test_exact_plus_no_regress_with_enabled_groups(tmp_path):
    """學習系統的同機關卡：啟用模型的分組只要求不退步，其他分組必須恰好相同（隔離）。"""
    a = _card(BASE, _fp())
    shot_better = _set(a, "a.pdf|screenshot", "e2e_score", 0.9)
    flags = ("--exact", "--no-regress", "--enabled-groups", "screenshot")
    assert _cli(tmp_path, a, shot_better, *flags) == 0
    assert _cli(tmp_path, a, _set(a, "a.pdf|screenshot", "e2e_score", 0.7), *flags) == 1  # 啟用的分組退步
    photo_better = _set(a, "a.pdf|photo", "e2e_score", 0.9)  # 沒啟用的分組：連進步都不行（截圖的模型動到了照片）
    assert _cli(tmp_path, a, photo_better, *flags) == 1
    res = S.compare(a, photo_better, exact=True, no_regress=True, enabled_groups=["screenshot"])
    assert res["exact"]["item_modes"] == {"no_regress": 1, "exact": 2}
    assert [(x["key"], x["mode"], x["kind"]) for x in res["exact"]["differences"]] == [("a.pdf|photo", "exact", "changed")]
    assert "啟用的分組：screenshot" in S.render_compare(res)
    assert _cli(tmp_path, a, photo_better, "--exact", "--no-regress", "--enabled-groups", "screenshot,photo") == 0
    assert _cli(tmp_path, a, photo_better, "--exact", "--no-regress") == 0  # 沒給分組：全部只要求不退步
    # 題目自己記了 groups 就用它，不用干擾種類推
    tagged = copy.deepcopy(a)
    next(e for e in tagged["evaluations"] if e["key"] == "a.pdf|photo")["groups"] = ["screenshot"]
    tagged_better = _set(tagged, "a.pdf|photo", "e2e_score", 0.9)
    assert _cli(tmp_path, tagged, tagged_better, *flags) == 0
    assert S.item_groups({"category": "scan"}) == ("photo",) and S.item_groups({"category": "native"}) == ("scanned_pdf",)
    assert S.item_groups({"category": "curved", "groups": {"0": "photo", "1": "screenshot"}}) == ("photo", "screenshot")
    assert S.item_groups({"category": "不認得"}) == ()
    with pytest.raises(ValueError):
        S.exact_compare(a, a, exact=False, no_regress=False)


# ====================================================================== 考卷不用 Claude


def test_scorecard_header_records_machine_and_pipeline_ai(tmp_path, monkeypatch):
    monkeypatch.setenv("MORTISE_PIPELINE_AI", "x")
    monkeypatch.delenv("MORTISE_PIPELINE_AI")
    card = S.run_scorecard(tmp_path / "out", "quick", jobs=1, items=[], outputs=["pdf"])
    assert "MORTISE_PIPELINE_AI" not in os.environ  # 跑完還原
    assert card["ai"]["pipeline_ai"] == "off" and card["machine"]["fingerprint"]["hash"] == MACH.fingerprint()["hash"]
    data = json.loads(Path(card["_paths"]["json"]).read_text(encoding="utf-8"))
    assert data["machine"]["fingerprint"]["hash"] == card["machine"]["fingerprint"]["hash"]
    md = Path(card["_paths"]["md"]).read_text(encoding="utf-8")
    assert "MORTISE_PIPELINE_AI=off" in md and "指紋 `" in md and "沒有（全部用規則）" in md
    # 表頭另記 -ocr、-uv（只供查看，不算進機器指紋的雜湊）；預設不用任何模型
    fp = card["machine"]["fingerprint"]
    assert fp["ocr"] == card["engine"]["components"]["ocr"]["hash"][:6] and fp["uv"] == card["engine"]["components"]["uvdoc"]["tag"]
    assert MACH.fingerprint_hash(fp) == fp["hash"]
    assert card["models"] == {"fingerprint": "", "active": []}
    monkeypatch.setenv("MORTISE_PIPELINE_AI", "replay")  # 環境已經設了就照它
    card = S.run_scorecard(tmp_path / "out2", "quick", jobs=1, items=[], outputs=["pdf"])
    assert card["ai"]["pipeline_ai"] == "replay" and os.environ["MORTISE_PIPELINE_AI"] == "replay"


def test_models_flag_is_wired_with_lazy_import(tmp_path, monkeypatch):
    """--models：給了才載入模型清單（mortise.decide 的 load_models_file），設定物件帶著模型組，成績單記判斷指紋與（判斷點、分組、模型 id）。
    這裡用假的 mortise.decide.model 與假的 Config.load 驗接線（判斷點框架由另一個任務交付）。"""
    import sys
    import types

    from mortise.config import Config

    class FakeSet:
        def __bool__(self):
            return True

        def entries(self):
            return [("s5.bold", "screenshot", "s5.bold@0123abcd", "f" * 64, 0.8)]

    fake_ms = FakeSet()
    calls: dict = {}

    def load_models_file(path, *, on_error=None):
        calls["path"] = str(path)
        on_error("s5.font", "photo", "sha256")  # 一項壞掉：略過並回報
        return fake_ms

    mod = types.ModuleType("mortise.decide.model")
    mod.load_models_file = load_models_file
    mod.fingerprint = lambda ms: "abcdef0123456789" if ms is fake_ms else ""
    pkg = types.ModuleType("mortise.decide")
    pkg.model = mod
    monkeypatch.setitem(sys.modules, "mortise.decide", pkg)
    monkeypatch.setitem(sys.modules, "mortise.decide.model", mod)
    real_load = Config.load.__func__

    def fake_load(cls, override=None, **kw):
        cfg = real_load(cls, override)
        if "models" in kw:
            calls["models"] = kw["models"]
            object.__setattr__(cfg, "models", kw["models"])  # 判斷點框架交付後 Config 也許不讓直接指定
        return cfg

    monkeypatch.setattr(Config, "load", classmethod(fake_load))
    # 引擎版本怎麼納入模型（-dm）由判斷點框架的任務驗（tests/test_engine_models.py）；這裡只驗「describe 拿到的是帶模型的 cfg」，
    # 真正算版本時換回沒有模型的同一份設定，免得假的模型組碰到真的框架
    from mortise import engine as E

    real_describe = E.describe

    def fake_describe(cfg=None):
        calls["describe_models"] = getattr(cfg, "models", None)
        return real_describe(Config(cfg.data) if cfg is not None else None)

    monkeypatch.setattr(E, "describe", fake_describe)
    models = tmp_path / "active.json"
    models.write_text("{}", encoding="utf-8")
    card = S.run_scorecard(tmp_path / "out", "quick", jobs=1, items=[], outputs=["pdf"], models_path=models)
    assert calls["path"] == str(models) and calls["models"] is fake_ms and calls["describe_models"] is fake_ms
    assert card["models"] == {"fingerprint": "abcdef0123456789", "active": [["s5.bold", "screenshot", "s5.bold@0123abcd"]]}
    assert any(e["where"] == "models" and "s5.font" in e["error"] for e in card["errors"])  # 載入失敗的項目要看得到
    assert str(tmp_path) not in json.dumps(card["models"])  # 不記檔案路徑
    assert "s5.bold／screenshot：s5.bold@0123abcd" in Path(card["_paths"]["md"]).read_text(encoding="utf-8")
    # 沒給 --models：不碰模型清單
    calls.clear()
    card = S.run_scorecard(tmp_path / "out2", "quick", jobs=1, items=[], outputs=["pdf"])
    assert "path" not in calls and "models" not in calls and card["models"] == {"fingerprint": "", "active": []}
    assert not calls["describe_models"]  # 沒有模型（今天的 Config 沒有 models；框架交付後是空的模型組）


def test_eval_main_defaults_pipeline_ai_off(tmp_path, monkeypatch):
    from mortise.eval.__main__ import main

    monkeypatch.setenv("MORTISE_PIPELINE_AI", "x")
    monkeypatch.delenv("MORTISE_PIPELINE_AI")
    a = _card(BASE, _fp())
    p = _write(tmp_path, "a.json", a)
    assert main(["scorecard", "compare", p, p, "--exact"]) == 0
    assert os.environ.get("MORTISE_PIPELINE_AI") == "off"
    monkeypatch.setenv("MORTISE_PIPELINE_AI", "replay")
    assert main(["scorecard", "compare", p, p]) == 0
    assert os.environ["MORTISE_PIPELINE_AI"] == "replay"


def test_unregistered_content_metric_is_still_compared(tmp_path):
    """審查 F9：成績單裡出現沒登記在指標表的內容指標（例如新加的指標忘了登記），--exact 照樣要比，不同就算不同；
    計時指標（登記的看單位、沒登記的看名稱，例如 quad_ms、xxx_seconds）照樣不比。"""
    a = _card(BASE, _fp())
    a = _set(a, "a.pdf|photo", "new_metric", 0.5)
    a = _set(a, "a.pdf|photo", "render_seconds", 1.0)
    b = _set(a, "a.pdf|photo", "new_metric", 0.6)
    b = _set(b, "a.pdf|photo", "render_seconds", 9.0)
    assert "new_metric" not in S.CONTENT_METRICS
    res = S.compare(a, b, exact=True)["exact"]
    assert not res["ok"] and [(d["metric"], d["kind"]) for d in res["differences"]] == [("new_metric", "changed")]
    assert "render_seconds" in res["not_compared"] and "new_metric" not in res["not_compared"]
    assert _cli(tmp_path, a, b, "--exact") == 1
    assert S.is_timing_metric("quad_ms") and S.is_timing_metric("seconds_per_page") and not S.is_timing_metric("page_cer")
