"""⑤的判斷點接點與流水線的修正單來源檢查（不跑整條流水線的小測試）。

- _relative_bold() 拆出群組中位數的小函式之後，規則的答案與拆之前完全相同（拿舊的寫法逐一比對）。
- bold／italic 修正值的解讀。
- ②到⑤非使用者來源的修正單被拒絕（規格 5.1 第 1 項、8.1 第 9 項的流水線那一半）。
- ⑤的判斷指紋：只有這份文件的分組有模型時才非空。
"""

from __future__ import annotations

import json
import random

import pytest

from mortise.artifacts import Correction, CorrectionSource, Intent
from mortise.config import Config
from mortise.decide import model as M
from mortise.decide import slots as S
from mortise.pipeline import Pipeline
from mortise.pipeline.runner import PipelineError, decide_key, user_correction
from mortise.stages import s5_settings as s5


def _old_relative_bold(pt, ratio, samples, c):
    """地基之前的寫法（照抄），用來確認拆開之後規則的答案不變。"""
    group = sorted((r, n) for p_, r, n in samples if abs(p_ - pt) <= 0.25 * pt)
    if sum(n for _, n in group) < c.get("bold_group_min_chars", 30):
        return None
    total = sum(n for _, n in group)
    acc, median = 0.0, group[-1][0]
    for r, n in group:
        acc += n
        if acc >= total / 2:
            median = r
            break
    return ratio >= median * c.get("bold_relative_ratio", 1.3)


def test_relative_bold_unchanged_after_split():
    rng = random.Random(20261207)
    c = Config.load().section("settings")
    for _ in range(400):
        samples = [(rng.uniform(6, 40), rng.uniform(0.04, 0.2), rng.randint(1, 30)) for _ in range(rng.randint(0, 40))]
        pt, ratio = rng.uniform(6, 40), rng.uniform(0.04, 0.2)
        want = _old_relative_bold(pt, ratio, samples, c)
        assert s5._relative_bold(pt, ratio, samples, c) == want
        median, n = s5._bold_group(pt, samples, c)
        assert n == sum(k for p_, _, k in samples if abs(p_ - pt) <= 0.25 * pt)
        assert (median is None) == (want is None)
        assert s5._relative_from_group(ratio, median, c) == want


@pytest.mark.parametrize("value,flag", [(True, True), (False, False), ("true", True), ("False", False), (1, True), (0, False),
                                        ("yes", None), (None, None), (2, None), ([], None)])
def test_bold_value_parsing(value, flag):
    assert s5._as_bool(value) == flag


def _bad(stage: int, source: CorrectionSource) -> Correction:
    return Correction(id=f"x{stage}{source.value}", target_stage=stage, field="text", new_value="?", element_id="p001-t-00000000", source=source)


@pytest.mark.parametrize("stage", [2, 3, 4, 5])
@pytest.mark.parametrize("source", [CorrectionSource.AI, CorrectionSource.VERIFY])
def test_non_user_corrections_for_stages_2_to_5_are_rejected(tmp_path, stage, source):
    pipe = Pipeline(tmp_path / "job", Config.load())
    ok = user_correction(5, "bold", True, element_id="p001-tb-00000000", page_index=0)
    with pytest.raises(ValueError):
        pipe.add_corrections([ok, _bad(stage, source)])
    assert pipe.state["corrections"] == []  # 一張都沒有加
    state = tmp_path / "job" / "job.json"
    if state.exists():
        assert json.loads(state.read_text(encoding="utf-8")).get("corrections") == []


def test_user_and_downstream_corrections_still_accepted(tmp_path):
    pipe = Pipeline(tmp_path / "job", Config.load())
    pipe.add_corrections([user_correction(5, "bold", True, element_id="p001-tb-00000000", page_index=0)])
    pipe.add_corrections([_bad(6, CorrectionSource.VERIFY), _bad(1, CorrectionSource.AI), _bad(7, CorrectionSource.AI)])
    assert len(pipe.state["corrections"]) == 4
    assert [c.field for c in pipe._for_stage(5)] == ["bold"]


def test_hand_edited_job_file_with_non_user_correction_is_refused(tmp_path):
    """有人直接改 job.json 塞進不是使用者的⑤修正：流水線讀到時拒絕（不把它當成你的修正上鎖）。"""
    job = tmp_path / "job"
    pipe = Pipeline(job, Config.load())
    pipe.start(_blank_png(tmp_path), "blank.png", Intent())
    state = json.loads((job / "job.json").read_text(encoding="utf-8"))
    state["corrections"].append(_bad(5, CorrectionSource.AI).model_dump(mode="json"))
    (job / "job.json").write_text(json.dumps(state), encoding="utf-8")
    again = Pipeline(job, Config.load())
    with pytest.raises(PipelineError):
        again._for_stage(5)
    assert again._for_stage(6) == []


def _blank_png(tmp_path):
    from PIL import Image

    p = tmp_path / "blank.png"
    Image.new("RGB", (40, 30), "white").save(p)
    return p


def _pack() -> dict:
    cols = list(S.columns("s5.bold"))
    n = len(cols)
    body = {"format": M.FORMAT, "slot": "s5.bold", "schema": "1", "kind": "binary", "features": cols,
            "ranges": {"lo": [-1e6] * n, "hi": [1e6] * n, "margin": 0.1}, "algo": "logreg",
            "logreg": {"mean": [0.0] * n, "scale": [1.0] * n, "coef": [0.0] * n, "intercept": 0.0}, "gbdt": None,
            "calibration": {"type": "none"}, "tau": 0.5}
    sha = M.pack_sha256(body)
    return {**body, "sha256": sha, "id": M.model_id("s5.bold", sha)}


def test_decide_key_only_when_a_model_applies():
    cfg = Config.load()
    assert decide_key(cfg, 5, ["screenshot", "photo"]) == ""
    m = cfg.with_models(M.ModelSet((M.active_model(_pack(), "screenshot"),)))
    assert m.data is cfg.data and cfg.models is M.EMPTY_MODELS
    assert decide_key(m, 5, ["photo", "scanned_pdf"]) == ""
    assert decide_key(m, 7, ["screenshot"]) == ""
    k = decide_key(m, 5, ["photo", "screenshot"])
    assert len(k) == 16 and k == decide_key(m, 5, {"screenshot"})


def test_apply_feedback_does_not_relabel_non_user_corrections(tmp_path, monkeypatch, caplog):
    """審查 F7：回饋檔裡寫明不是使用者的修正單（例如 AI 的⑤修正），apply_feedback 不可以把它改成使用者的來源送進流水線
    （那會繞過「②到⑤只收使用者修正」、被當成你的修正上鎖）。使用者的照收；其他略過並記一筆警告。"""
    import logging

    from mortise.eval import feedback as F

    pipe = Pipeline(tmp_path / "job", Config.load())
    monkeypatch.setattr(pipe, "run", lambda *a, **k: "ran")
    ok = user_correction(5, "bold", True, element_id="p001-tb-00000000", page_index=0)
    fb = F.Feedback(sample="s", corrections=[ok, _bad(5, CorrectionSource.AI), _bad(6, CorrectionSource.VERIFY)])
    caplog.set_level(logging.WARNING)
    assert F.apply_feedback(pipe, fb) == "ran"
    assert [(c.id, c.source) for c in pipe.corrections] == [(ok.id, CorrectionSource.USER)]
    assert any("不是使用者的修正單" in r.getMessage() for r in caplog.records)
    # parse_feedback 沒寫來源 → 預設使用者，照常收
    fb2 = F.parse_feedback({"sample": "s", "corrections": [{"target_stage": 5, "page_index": 0, "element_id": "p001-tb-1", "field": "bold", "new_value": True}]})
    F.apply_feedback(pipe, fb2)
    assert len(pipe.corrections) == 2 and all(c.source == CorrectionSource.USER for c in pipe.corrections)
