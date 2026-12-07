"""「完全不用 Claude」的開關與回放模式（規格 8.1 驗收第 6 條）：全部離線、用假供應商。

- MORTISE_AI=off：環境裡有金鑰也一樣不用 Claude（NullProvider）；
- MORTISE_PIPELINE_AI=off：流水線不用 Claude；=replay：只讀工作資料夾裡已存的回答，從不連網；
- 一份先用假供應商跑過的工作，用 replay 重跑：③④快取命中、沒有任何呼叫、帳本不多一列。
"""

import json
import re
import shutil
from pathlib import Path

import pytest

from mortise.ai import AiDispatcher, AiTask
from mortise.ai import providers as P
from mortise.ai.providers import FakeProvider, NullProvider, ReplayProvider
from mortise.artifacts import Intent
from mortise.config import Config
from mortise.pipeline import Pipeline

FIX = Path(__file__).parent / "fixtures" / "slide_basic.pdf"
AI_CFG = Config.load().section("ai")
REAL_MAKE_PROVIDER = P.make_provider


def _items(text):
    return [(int(n), kind, rest) for n, kind, rest in re.findall(r"^(\d+)\. \[(\w+)\] ?(.*)$", text, flags=re.M)]


def good_answer(system, text, image, schema):
    items = _items(text)
    roles = [{"n": n, "role": "title" if rest.startswith("Mortise") else "body"} for n, kind, rest in items if kind == "paragraph"]
    return {"roles": roles, "reading_order": [n for n, _, _ in reversed(items)]}


@pytest.fixture
def no_network_client(monkeypatch):
    """真的 SDK 用戶端一建立就算失敗：證明這些路徑從不連網。"""
    import anthropic

    def boom(*a, **k):
        raise AssertionError("不應該建立 Anthropic 用戶端")

    monkeypatch.setattr(anthropic, "Anthropic", boom)


# ====================================================================== 開關


def test_claude_off_wins_even_with_a_key(monkeypatch, no_network_client):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-not-real")
    monkeypatch.setenv("MORTISE_AI", "off")
    for mode in ("on", "replay", "off"):
        monkeypatch.setenv("MORTISE_PIPELINE_AI", mode)
        assert isinstance(P.make_provider(AI_CFG), NullProvider), mode
        assert P.claude_off() and P.pipeline_ai_mode() == "off"
    d = AiDispatcher(AI_CFG, cache_dir=None)
    assert not d.enabled and d.provider.name == "none"


def test_key_and_switches_on_gives_the_real_provider_without_connecting(monkeypatch, no_network_client):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-not-real")
    monkeypatch.delenv("MORTISE_AI")
    monkeypatch.delenv("MORTISE_PIPELINE_AI")
    p = P.make_provider(AI_CFG)
    assert isinstance(p, P.AnthropicProvider) and p.available()  # 只看憑證，沒有建立用戶端
    monkeypatch.setenv("MORTISE_AI", "on")
    monkeypatch.setenv("MORTISE_PIPELINE_AI", "1")
    assert isinstance(P.make_provider(AI_CFG), P.AnthropicProvider)


def test_pipeline_switch_off_and_typos_mean_off(monkeypatch, no_network_client):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-not-real")
    monkeypatch.setenv("MORTISE_AI", "on")
    for v in ("off", "0", "false", "Of", "replya", "no"):
        monkeypatch.setenv("MORTISE_PIPELINE_AI", v)
        assert isinstance(P.make_provider(AI_CFG), NullProvider), v
    monkeypatch.setenv("MORTISE_PIPELINE_AI", "on")
    for v in ("0", "false", "nope"):
        monkeypatch.setenv("MORTISE_AI", v)  # 總開關打錯字也當作關
        assert P.claude_off(), v
    monkeypatch.setenv("MORTISE_AI", "on")
    assert isinstance(P.make_provider({**AI_CFG, "enabled": False}), NullProvider)
    assert isinstance(P.make_provider({**AI_CFG, "provider": "none"}), NullProvider)


def test_replay_provider_never_calls(monkeypatch, no_network_client, tmp_path):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("MORTISE_AI", "on")
    monkeypatch.setenv("MORTISE_PIPELINE_AI", " Replay ")
    p = P.make_provider(AI_CFG)
    assert isinstance(p, ReplayProvider) and p.available() and p.model == AI_CFG.get("model")  # 沒有金鑰也行：根本不呼叫
    c = p.complete("s", "t", None, {}, 100)
    assert c.data is None and c.bill == "none"
    d = AiDispatcher(AI_CFG, cache_dir=tmp_path, job="j")
    task = AiTask(name="structure.roles_order", prompt_version="1", system="s", text="沒有存過的題目", schema={}, validate=lambda x: None, page_index=0)
    assert d.ask(task) is None
    assert not (tmp_path / "costs.jsonl").exists()  # 不預扣、不記帳
    log = [json.loads(x) for x in (tmp_path / "calls.jsonl").read_text(encoding="utf-8").splitlines()]
    assert log[-1]["skipped"] == "replay"
    assert not (tmp_path / "provider.json").exists()  # 回放不改「原本那一次」的紀錄


# ====================================================================== 整份工作的回放


@pytest.fixture(scope="module")
def faked_job(tmp_path_factory):
    """先用假供應商把 slide_basic.pdf 跑完一次（走真的 Pipeline._ai()，只把 make_provider 換成假供應商）。"""
    made = []

    def fake_make_provider(cfg):
        p = FakeProvider(good_answer)
        made.append(p)
        return p

    root = tmp_path_factory.mktemp("replay")
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("mortise.ai.dispatcher.make_provider", fake_make_provider)
        pipe = Pipeline(root / "job")
        pipe.start(FIX, FIX.name, Intent())
        pipe.run()
    calls = sum(len(p.calls) for p in made)
    assert calls > 0, "假供應商應該被問過"
    return root / "job", calls


def _copy(faked_job, tmp_path) -> Path:
    src, _ = faked_job
    dst = tmp_path / "job"
    shutil.copytree(src, dst)
    return dst


def _replay_env(monkeypatch):
    monkeypatch.setattr("mortise.ai.dispatcher.make_provider", REAL_MAKE_PROVIDER)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("MORTISE_AI", "on")
    monkeypatch.setenv("MORTISE_PIPELINE_AI", "replay")


def _ledger_lines(job: Path) -> int:
    p = job / "ai" / "costs.jsonl"
    return len(p.read_text(encoding="utf-8").splitlines()) if p.exists() else 0


def _run(job: Path):
    events = []
    pipe = Pipeline(job, on_event=events.append)
    pipe.run()
    return pipe, events


def _status(events, stage):
    return {e["status"] for e in events if e["stage"] == stage}


def test_replay_rerun_hits_stage3_and_4_cache_without_calls(faked_job, tmp_path, monkeypatch, no_network_client):
    job = _copy(faked_job, tmp_path)
    before = _ledger_lines(job)
    assert before > 0
    rec = json.loads((job / "ai" / "provider.json").read_text(encoding="utf-8"))
    assert rec == {"name": "fake", "model": "fake-model", "enabled": True}
    _replay_env(monkeypatch)
    pipe, events = _run(job)
    ai = pipe._ai()
    assert isinstance(ai.provider, ReplayProvider) and ai.provider.model == "fake-model"  # 照原本那一次的供應商
    assert _status(events, 3) == {"cached"} and _status(events, 4) == {"cached"}
    assert _ledger_lines(job) == before  # 沒有任何預扣或結算
    assert json.loads((job / "ai" / "provider.json").read_text(encoding="utf-8")) == rec


def test_replay_recomputed_stage4_uses_stored_answers(faked_job, tmp_path, monkeypatch, no_network_client):
    """④要重算（這裡直接刪掉④的產物）：回放從工作資料夾裡存的回答拿，不呼叫，結果跟原本一樣。"""
    job = _copy(faked_job, tmp_path)
    original = (job / "artifacts" / "s4" / "page-001.json").read_text(encoding="utf-8")
    (job / "artifacts" / "s4" / "page-001.json").unlink()
    before = _ledger_lines(job)
    _replay_env(monkeypatch)
    pipe, events = _run(job)
    assert _status(events, 3) == {"cached"} and "start" in _status(events, 4)
    assert (job / "artifacts" / "s4" / "page-001.json").read_text(encoding="utf-8") == original
    log = [json.loads(x) for x in (job / "ai" / "calls.jsonl").read_text(encoding="utf-8").splitlines()]
    assert log[-1].get("cached") is True
    assert _ledger_lines(job) == before


def test_replay_without_stored_answers_falls_back_to_rules(faked_job, tmp_path, monkeypatch, no_network_client):
    job = _copy(faked_job, tmp_path)
    for f in (job / "ai").glob("*.json"):
        if f.name != "provider.json":
            f.unlink()  # 存的回答都不見了
    (job / "artifacts" / "s4" / "page-001.json").unlink()
    before = _ledger_lines(job)
    _replay_env(monkeypatch)
    pipe, events = _run(job)
    assert "start" in _status(events, 4)
    log = [json.loads(x) for x in (job / "ai" / "calls.jsonl").read_text(encoding="utf-8").splitlines()]
    assert any(x.get("skipped") == "replay" for x in log)
    assert _ledger_lines(job) == before
    assert pipe.state.get("status") == "done"


def test_replay_of_a_job_that_ran_without_ai(tmp_path, monkeypatch, no_network_client):
    """原本就沒用 AI 的工作（測試預設 MORTISE_AI=off）：回放照樣當作沒有 AI，③④快取命中，不會整個重算。"""
    job = tmp_path / "plain"
    pipe = Pipeline(job)
    pipe.start(FIX, FIX.name, Intent())
    pipe.run()
    assert json.loads((job / "ai" / "provider.json").read_text(encoding="utf-8"))["enabled"] is False
    _replay_env(monkeypatch)
    pipe2, events = _run(job)
    assert isinstance(pipe2._ai().provider, NullProvider)
    assert _status(events, 3) == {"cached"} and _status(events, 4) == {"cached"}
    assert _ledger_lines(job) == 0


# ====================================================================== 指令列的 --models


def test_cli_models_argument(monkeypatch, tmp_path):
    from mortise import cli
    from mortise.pipeline import PipelineError

    monkeypatch.delenv("MORTISE_MODELS", raising=False)
    assert cli._config(None) is None and cli._config("none") is None and cli._config(" ") is None
    monkeypatch.setenv("MORTISE_MODELS", "none")
    assert cli._config(None) is None
    with pytest.raises(PipelineError):
        cli._config(str(tmp_path / "沒有這個檔.json"))
    monkeypatch.setenv("MORTISE_MODELS", str(tmp_path / "也沒有.json"))
    with pytest.raises(PipelineError):
        cli._config(None)
