"""引擎版本與判斷點模型（規格 2.6、8.1 第 2 項）。

- 沒有模型時版本字串不含 -dm、components 沒有 decide 這一項（跟地基之前一樣）。
- 改學習系統的設定檔、設不設 MORTISE_LEARN、MORTISE_AI、MORTISE_PIPELINE_AI 都不影響 engine.describe()。
- 放了模型（active.json 格式的清單）才多 -dm；清單內容（模型、門檻）換了，-dm 跟著變；同樣內容同樣的 -dm。
- 成績單的檔名就是引擎版本：放與不放模型的檔名不同。
- 引擎的原始碼指紋不含 mortise/learn。
全部用手寫的假模型包，不訓練、不連網。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from mortise import engine
from mortise.config import Config
from mortise.decide import model as M
from mortise.decide import slots as S


def _seal(pack: dict) -> dict:
    body = {k: v for k, v in pack.items() if k not in ("id", "sha256")}
    sha = M.pack_sha256(body)
    return {**body, "sha256": sha, "id": M.model_id(body["slot"], sha)}


def _pack(weight: float = 100.0) -> dict:
    cols = list(S.columns("s5.bold"))
    n = len(cols)
    coef = [0.0] * n
    coef[cols.index("stroke_ratio")] = weight
    return _seal({
        "format": M.FORMAT, "slot": "s5.bold", "schema": "1", "kind": "binary", "group": "screenshot", "features": cols,
        "ranges": {"lo": [-1e6] * n, "hi": [1e6] * n, "margin": 0.1}, "algo": "logreg",
        "logreg": {"mean": [0.0] * n, "scale": [1.0] * n, "coef": coef, "intercept": -5.0}, "gbdt": None,
        "calibration": {"type": "none"}, "tau": 0.5,
    })


def _active(root: Path, packs: dict[str, dict], tau: float = 0.6) -> Path:
    """在 root 底下排成學習資料夾的樣子：registry/active.json ＋ models/<判斷點>/<id>/model.json。"""
    slots: dict = {}
    for group, p in packs.items():
        d = root / "models" / p["slot"] / p["id"]
        d.mkdir(parents=True, exist_ok=True)
        (d / "model.json").write_text(json.dumps(p), encoding="utf-8")
        slots.setdefault(p["slot"], {})[group] = {"model": p["id"], "sha256": p["sha256"], "tau": tau, "state": "live"}
    f = root / "registry" / "active.json"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps({"format": M.ACTIVE_FORMAT, "slots": slots}), encoding="utf-8")
    return f


@pytest.fixture(scope="module")
def plain():
    return engine.describe(Config.load())


def test_no_models_no_dm(plain):
    assert "-dm" not in plain["version"]
    assert "decide" not in plain["components"]
    assert Config.load().models is M.EMPTY_MODELS
    assert Config(Config.load().data).models is M.EMPTY_MODELS  # 直接建 Config(data) 也一樣
    assert engine.cached_version(Config.load()) == plain["version"]


def test_learning_settings_and_switches_do_not_change_describe(plain, tmp_path, monkeypatch):
    learn = tmp_path / "learn"
    learn.mkdir()
    (learn / "learn.toml").write_text("[train]\nmax_rows = 12\nenabled = true\n", encoding="utf-8")
    for env in ({"MORTISE_LEARN": str(learn)}, {"MORTISE_AI": "on"}, {"MORTISE_AI": "off"}, {"MORTISE_PIPELINE_AI": "replay"},
                {"MORTISE_PIPELINE_AI": "on", "MORTISE_AI": "on", "MORTISE_LEARN": str(learn)}):
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        d = engine.describe(Config.load())
        assert d["version"] == plain["version"] and d["name"] == plain["name"], env
    (learn / "learn.toml").write_text("[train]\nmax_rows = 99\n", encoding="utf-8")
    assert engine.describe(Config.load())["version"] == plain["version"]
    monkeypatch.delenv("MORTISE_LEARN")
    assert engine.describe(Config.load())["version"] == plain["version"]


def test_active_content_changes_dm(plain, tmp_path):
    a = _active(tmp_path / "a", {"screenshot": _pack()})
    b = _active(tmp_path / "b", {"screenshot": _pack()})  # 同樣內容、不同資料夾
    c = _active(tmp_path / "c", {"screenshot": _pack()}, tau=0.9)  # 門檻不同
    d = _active(tmp_path / "d", {"screenshot": _pack(120.0)})  # 模型不同
    e = _active(tmp_path / "e", {"photo": _pack()})  # 分組不同
    va, vb, vc, vd, ve = (engine.describe(Config.load(models=M.load_models_file(p)))["version"] for p in (a, b, c, d, e))
    assert va.startswith(plain["version"] + "-dm") and len(va) == len(plain["version"]) + 9
    assert va == vb
    assert len({va, vc, vd, ve}) == 4
    comp = engine.describe(Config.load(models=M.load_models_file(a)))["components"]["decide"]
    assert comp["active"] == [["s5.bold", "screenshot", _pack()["id"], 0.6]]
    cfg = Config.load().with_models(M.load_models_file(a))
    assert engine.cached_version(cfg) == va
    assert engine.describe(Config.load())["version"] == plain["version"]  # 沒有模型的設定不受影響
    # 清單裡的模型全部被暫停：等於沒有模型
    data = json.loads(a.read_text())
    data["slots"]["s5.bold"]["screenshot"]["state"] = "suspended"
    a.write_text(json.dumps(data))
    assert engine.describe(Config.load(models=M.load_models_file(a)))["version"] == plain["version"]


def test_scorecard_file_name_differs_with_models(plain, tmp_path):
    """成績單的檔名是 <引擎版本>.json：用空的題目清單跑 run_scorecard，放與不放模型各一次，檔名不同。"""
    from mortise.eval import scorecard

    f = _active(tmp_path / "learn", {"screenshot": _pack()})
    a = scorecard.run_scorecard(tmp_path / "a", "quick", jobs=1, items=[])
    b = scorecard.run_scorecard(tmp_path / "b", "quick", jobs=1, items=[], models_path=f)
    without, with_models = Path(a["_paths"]["json"]).stem, Path(b["_paths"]["json"]).stem
    assert without == plain["version"] == a["engine"]["version"]
    assert with_models == b["engine"]["version"] != without and with_models.startswith(without + "-dm")
    assert not any(e.get("where") == "models" for e in b["errors"])
    assert scorecard._models_record(scorecard._load_cfg(None, f))["active"] == [["s5.bold", "screenshot", _pack()["id"]]]


def test_source_fingerprint_excludes_learn():
    assert "learn" in engine._SRC_EXCLUDE


def test_engine_does_not_import_learning_system():
    """引擎（流水線、各階段、decide、engine、config）不可以 import mortise.learn，也不 import scikit-learn。"""
    code = ("import sys, mortise.engine, mortise.pipeline.runner, mortise.decide, mortise.stages.s5_settings, mortise.stages.s7_verify;"
            "bad = sorted(m for m in sys.modules if m.startswith('mortise.learn') or m.startswith('sklearn'));"
            "print(','.join(bad))")
    root = Path(__file__).resolve().parents[1]
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(root), os.environ.get("PYTHONPATH", "")]).rstrip(os.pathsep)}
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True, timeout=120, cwd=root, env=env)
    assert out.stdout.strip() == ""
