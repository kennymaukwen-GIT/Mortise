"""花費帳本（mortise/ai/budget.py）與分派器的預扣、結算、重送：全部用假供應商、離線、不花錢。

對照規格 8.1 驗收第 7 條：
- 同一份工作連續建立 3 個 Pipeline，累計金額不歸零；
- 假供應商逾時 → 帳本照預扣金額結算；
- 連續 100 次呼叫，記帳總額 ≤ 上限（另含兩個 Pipeline 同時跑、8 條執行緒搶同一本帳）；
- costs.lock 被佔住時，200 毫秒內放棄這次呼叫（另一個程序拿著鎖）；
- 轉檔每月上限、區網每日上限各一個測試。
"""

import copy
import json
import os
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from mortise.ai import AiDispatcher, AiTask
from mortise.ai import budget as B
from mortise.ai.providers import AnthropicProvider, Completion, FakeProvider
from mortise.config import Config
from mortise.pipeline import Pipeline

CFG = {**Config.load().section("ai"), "retry_backoff_s": 0}
SECRET_TEXT = "合成文件的字ZQX-7731"  # 用來確認帳本裡不會出現問題的文字


def _task(n: int = 0, *, page: int | None = 0, max_tokens: int = 1000) -> AiTask:
    return AiTask(
        name="structure.roles_order", prompt_version="1", system="系統提示", text=f"{SECRET_TEXT} 第 {n} 題",
        schema={"type": "object"}, validate=lambda d: None if d.get("ok") else "不合法", page_index=page, max_tokens=max_tokens,
    )


def _ok(*_):
    return {"ok": True}


def _rows(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


class Clock:
    def __init__(self, t: datetime):
        self.t = t

    def __call__(self) -> datetime:
        return self.t


# ====================================================================== 價格與估算


def test_prices_and_worst_case_formula():
    # 價格表：claude-opus-5-5 輸入 4、輸出 20、快取讀取 0.20、快取寫入 5（5 分鐘）／8（1 小時）
    p = B.PRICES["claude-opus-5-5"]
    assert (p["input"], p["output"], p["cache_read"], p["cache_write"], p["cache_write_1h"]) == (4.0, 20.0, 0.20, 5.0, 8.0)
    # 最壞情況：(1 + 備援段數) × (估計輸入 × 最貴輸入價 + max_tokens × 最貴輸出價)；表裡最貴是 5／25（備援可能用到的 opus-4-8）
    assert B.worst_case_usd(1000, 2000, fallback_segments=1) == pytest.approx(2 * (1000 * 5 + 2000 * 25) / 1e6)
    assert B.worst_case_usd(1000, 2000, fallback_segments=0) == pytest.approx((1000 * 5 + 2000 * 25) / 1e6)
    # 設定檔的單價更貴就用設定檔的
    assert B.worst_case_usd(1000, 0, fallback_segments=0, cfg={"price_input_per_mtok": 9.0, "price_output_per_mtok": 1.0}) == pytest.approx(9000 / 1e6)


def test_usage_cost_counts_cache_and_fallback_segments():
    u = [B.Usage("claude-opus-5-5", input=1000, output=500, cache_write=2000, cache_read=10000, cache_write_1h=500)]
    want = (1000 * 4 + 500 * 20 + 1500 * 5.0 + 500 * 8.0 + 10000 * 0.20) / 1e6
    assert B.usage_cost(u) == pytest.approx(want)
    # 備援：第一段被拒（主要模型），第二段由 opus-4-8 回答，各用自己的價格
    segs = [B.Usage("claude-opus-5-5", input=3000, output=100), B.Usage("claude-opus-4-8", input=3000, output=800)]
    assert B.usage_cost(segs) == pytest.approx((3000 * 4 + 100 * 20 + 3000 * 5 + 800 * 25) / 1e6)
    # 表裡沒有的模型：用最貴的價格（寧可多算）
    assert B.usage_cost([B.Usage("some-unknown-model", input=1000, output=1000)]) == pytest.approx((1000 * 5 + 1000 * 25) / 1e6)


def test_estimate_input_tokens_is_conservative():
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (1500, 1000), "white").save(buf, format="PNG")
    png = buf.getvalue()
    assert B.image_tokens(png) == 2000  # 1500×1000÷750
    buf2 = io.BytesIO()
    Image.new("RGB", (6000, 4000), "white").save(buf2, format="PNG")
    assert B.image_tokens(buf2.getvalue()) == B.IMAGE_TOKENS_MAX  # 太大的圖伺服器會先縮小
    assert B.image_tokens(b"not a png") == B.IMAGE_TOKENS_MAX
    text = "中文三個位元組"
    n = B.estimate_input_tokens("sys", text, png, {"a": 1})
    assert n == 3 + len(text.encode("utf-8")) + len(json.dumps({"a": 1}).encode()) + 2000 + B.REQUEST_OVERHEAD_TOKENS


# ====================================================================== 帳本本身


def test_reserve_settle_spent_and_row_format(tmp_path):
    led = B.CostLedger(tmp_path / "ai" / "costs.jsonl", limits=B.Limits(per_document_usd=1.0))
    r = led.reserve(purpose="pipeline:structure", usd=0.30, job="j1", model="claude-opus-5-5")
    assert r.ok and len(r.id) == 16 and r.reason == ""
    assert led.spent(job="j1") == pytest.approx(0.30)  # 還沒結算：預扣算進去
    got = led.settle(r, [B.Usage("claude-opus-5-5", input=1000, output=100)], bill="usage")
    assert got == pytest.approx((1000 * 4 + 100 * 20) / 1e6)
    assert led.spent(job="j1") == pytest.approx(got)
    assert led.settle(r, None, bill="reserved") == 0.0  # 同一筆不會結算兩次
    rows = _rows(tmp_path / "ai" / "costs.jsonl")
    assert [x["kind"] for x in rows] == ["reserve", "settle"]
    keys = {"v", "t", "id", "kind", "purpose", "job", "origin", "model", "input", "output", "cache_write", "cache_read", "usd", "bill", "reason"}
    assert all(set(x) == keys for x in rows)
    assert rows[1]["bill"] == "usage" and rows[1]["input"] == 1000 and rows[1]["t"].endswith("Z")
    assert (tmp_path / "ai" / "costs.lock").exists()
    # 另一個帳本物件（例如另一個 Pipeline）讀同一個檔，看到同樣的累計
    assert B.CostLedger(tmp_path / "ai" / "costs.jsonl").spent(job="j1") == pytest.approx(got)


def test_reserve_refuses_before_overspending_and_writes_refused_row(tmp_path):
    led = B.CostLedger(tmp_path / "c.jsonl", limits=B.Limits(per_document_usd=0.5))
    a = led.reserve(purpose="pipeline:x", usd=0.3, job="j", model="m")
    b = led.reserve(purpose="pipeline:x", usd=0.3, job="j", model="m")  # 0.3 + 0.3 > 0.5：還沒呼叫就擋下
    assert a.ok and not b.ok and b.reason == "per_document" and b.id == ""
    assert _rows(tmp_path / "c.jsonl")[-1]["kind"] == "refused"
    led.settle(a, [B.Usage("claude-opus-5-5", input=1000, output=100)], bill="usage")
    assert led.reserve(purpose="pipeline:x", usd=0.3, job="j", model="m").ok  # 結算後額度回來了
    # 別份工作不受這份工作的上限影響；不在 scope 裡的用途不受管
    assert led.reserve(purpose="pipeline:x", usd=0.4, job="other", model="m").ok
    assert led.reserve(purpose="learn:auditor", usd=9.0, job="j", model="m").ok


def test_settle_bills_reserved_and_none_and_missing_usage(tmp_path):
    led = B.CostLedger(None)
    r1 = led.reserve(purpose="pipeline:x", usd=0.2, job="j")
    assert led.settle(r1, None, bill="reserved") == pytest.approx(0.2)
    r2 = led.reserve(purpose="pipeline:x", usd=0.2, job="j")
    assert led.settle(r2, None, bill="none") == 0.0
    r3 = led.reserve(purpose="pipeline:x", usd=0.2, job="j")
    assert led.settle(r3, [], bill="usage") == pytest.approx(0.2)  # 說是照用量、卻沒有用量：照預扣算，不記 0
    assert led.spent(job="j") == pytest.approx(0.4)
    with pytest.raises(ValueError):
        led.settle(r3, None, bill="free")
    with pytest.raises(ValueError):
        led.reserve(purpose="pipeline:x", usd=float("nan"), job="j")


def test_mark_deleted_keeps_amounts(tmp_path):
    clock = Clock(datetime(2026, 12, 7, 3, 0, tzinfo=timezone.utc))
    led = B.CostLedger(tmp_path / "costs", tmp_path / "locks" / "costs.lock", B.Limits(monthly_usd=15.0), monthly=True, now=clock)
    r = led.reserve(purpose="pipeline:x", usd=0.1, job="j-del")
    led.settle(r, None, bill="reserved")
    clock.t = datetime(2027, 1, 2, tzinfo=timezone.utc)
    r2 = led.reserve(purpose="pipeline:x", usd=0.2, job="j-del")
    led.settle(r2, None, bill="reserved")
    led.reserve(purpose="pipeline:x", usd=0.05, job="keep")
    assert sorted(p.name for p in (tmp_path / "costs").iterdir()) == ["costs-202612.jsonl", "costs-202701.jsonl"]
    assert led.mark_deleted("j-del") == 4
    text = "".join(p.read_text(encoding="utf-8") for p in (tmp_path / "costs").glob("*.jsonl"))
    assert "j-del" not in text and text.count('"deleted"') == 4
    assert led.spent(job="j-del") == 0.0 and led.spent() == pytest.approx(0.35)  # 金額保留


def test_settle_goes_to_the_reservation_month(tmp_path):
    """跨月：月底預扣、月初結算，結算列寫進預扣那個月的檔，不會兩個月各算一次。"""
    clock = Clock(datetime(2026, 12, 31, 23, 59, 59, tzinfo=timezone.utc))
    led = B.CostLedger(tmp_path / "costs", tmp_path / "costs.lock", B.Limits(monthly_usd=1.0), monthly=True, now=clock)
    r = led.reserve(purpose="pipeline:x", usd=0.9, job="j")
    clock.t = datetime(2027, 1, 1, 0, 0, 1, tzinfo=timezone.utc)
    led.settle(r, None, bill="reserved")
    assert not (tmp_path / "costs" / "costs-202701.jsonl").exists()
    assert led.reserve(purpose="pipeline:x", usd=0.9, job="j2").ok  # 新的月份從 0 算


def test_monthly_pipeline_limit(tmp_path):
    """轉檔每月上限（learn.toml 的 pipeline_monthly_usd，預設 15 美元）：本月加總到了就不呼叫；下個月重新算。"""
    clock = Clock(datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc))
    led = B.CostLedger(tmp_path / "costs", tmp_path / "costs.lock", B.Limits(monthly_usd=15.0), monthly=True, now=clock)
    ok = 0
    for i in range(40):
        clock.t += timedelta(hours=12)
        r = led.reserve(purpose="pipeline:structure.roles_order", usd=1.0, job=f"j{i}")
        if not r.ok:
            assert r.reason == "monthly"
            break
        led.settle(r, None, bill="reserved")
        ok += 1
    assert ok == 15 and led.spent(scope="pipeline:", since=datetime(2026, 12, 1, tzinfo=timezone.utc)) == pytest.approx(15.0)
    assert led.reserve(purpose="learn:auditor", usd=1.0, job=None).ok  # 學習的花費不歸轉檔的上限管
    clock.t = datetime(2027, 1, 1, 0, 0, 5, tzinfo=timezone.utc)
    assert led.reserve(purpose="pipeline:structure.roles_order", usd=1.0, job="next-month").ok


def test_lan_daily_limit(tmp_path):
    """區網上傳的轉檔每日上限（預設 2 美元）：只算區網的工作；擁有者的工作不受影響；隔天（UTC）重新算。"""
    clock = Clock(datetime(2026, 12, 7, 1, 0, tzinfo=timezone.utc))
    led = B.CostLedger(tmp_path / "costs", tmp_path / "costs.lock", B.Limits(monthly_usd=15.0, lan_daily_usd=2.0), monthly=True, now=clock)
    lan = [led.reserve(purpose="pipeline:x", usd=0.5, job=f"lan{i}", origin="lan") for i in range(5)]
    assert [r.ok for r in lan] == [True, True, True, True, False] and lan[-1].reason == "lan_daily"
    assert led.reserve(purpose="pipeline:x", usd=0.5, job="mine", origin="owner").ok  # 擁有者照常
    for r in lan[:4]:
        led.settle(r, None, bill="none")  # 結算成 0 → 額度回來
    assert led.reserve(purpose="pipeline:x", usd=1.9, job="lan9", origin="lan").ok
    assert not led.reserve(purpose="pipeline:x", usd=0.2, job="lan10", origin="lan").ok
    clock.t = datetime(2026, 12, 8, 0, 0, 1, tzinfo=timezone.utc)
    assert led.reserve(purpose="pipeline:x", usd=1.9, job="lan11", origin="lan").ok


def test_daily_limit_for_learning_scope(tmp_path):
    led = B.CostLedger(tmp_path / "costs", tmp_path / "costs.lock", B.Limits(daily_usd=0.5, monthly_usd=8.0, scope="learn:"), monthly=True)
    assert led.reserve(purpose="learn:auditor", usd=0.3, job=None).ok
    r = led.reserve(purpose="learn:auditor", usd=0.3, job=None)
    assert not r.ok and r.reason == "daily"


# ====================================================================== 分派器：預扣、結算、重送


def test_three_pipelines_on_one_job_keep_accumulating(tmp_path, monkeypatch):
    """同一份工作連續建立 3 個 Pipeline：花費接著累計（以前每個 Pipeline 從 0 起算），每份文件的上限跨 Pipeline 有效。"""
    calls = []

    def fake_make_provider(cfg):
        p = FakeProvider(_ok, model="claude-opus-5-5")
        calls.append(p)
        return p

    monkeypatch.setattr("mortise.ai.dispatcher.make_provider", fake_make_provider)
    one = (1000 * 4 + 200 * 20) / 1e6  # 假供應商每次的實際用量：輸入 1000、輸出 200
    big = _task(99, max_tokens=4000)
    worst_big = B.worst_case_usd(B.estimate_input_tokens(big.system, big.text, None, big.schema), big.max_tokens, fallback_segments=1)
    data = copy.deepcopy(Config.load().data)
    data["ai"]["max_cost_per_document_usd"] = worst_big + 1.5 * one  # 一份全新的工作擋不到；累計 3 次之後就擋
    data["ai"]["retry_backoff_s"] = 0
    cfg = Config(data)
    job = tmp_path / "job-abc"
    seen = []
    for i in range(3):
        pipe = Pipeline(job, cfg=cfg)
        ai = pipe._ai()
        assert ai.job == "job-abc" and ai.costs.path == job / "ai" / "costs.jsonl"
        assert ai.ask(_task(i, max_tokens=500)) == {"ok": True}
        seen.append(ai.spent_usd)
    assert seen == pytest.approx([one, 2 * one, 3 * one])
    # 第 4 個 Pipeline：已花 3×0.008 美元，再加這題的最壞情況就超過上限 → 不呼叫（如果累計歸零，這題會被放行）
    pipe = Pipeline(job, cfg=cfg)
    assert pipe._ai().ask(big) is None
    assert len(calls[-1].calls) == 0
    log = [json.loads(x) for x in (job / "ai" / "calls.jsonl").read_text(encoding="utf-8").splitlines()]
    assert log[-1]["skipped"] == "budget_hit:per_document"
    assert pipe._ai().spent_usd == pytest.approx(3 * one)
    # 對照：別的工作目錄（從 0 起算）同一題會放行
    other = Pipeline(tmp_path / "job-other", cfg=cfg)
    assert other._ai().ask(big) == {"ok": True}


def test_timeout_is_billed_at_reserved_amount_and_retried_after_new_reservation(tmp_path):
    def slow(*_):
        raise TimeoutError("假的逾時")

    fake = FakeProvider(slow, model="claude-opus-5-5")
    d = AiDispatcher(CFG, cache_dir=tmp_path, provider=fake, job="j")
    task = _task(1)
    assert d.ask(task) is None
    assert len(fake.calls) == 3  # 自己重送 2 次（以前是 SDK 的 max_retries=2）
    rows = _rows(tmp_path / "costs.jsonl")
    reserves = [r for r in rows if r["kind"] == "reserve"]
    settles = [r for r in rows if r["kind"] == "settle"]
    assert len(reserves) == 3 and len(settles) == 3  # 每次重送前都再預扣一次
    worst = B.worst_case_usd(B.estimate_input_tokens(task.system, task.text, None, task.schema), task.max_tokens, fallback_segments=1, cfg=CFG)
    assert all(s["bill"] == "reserved" and s["usd"] == pytest.approx(worst) and s["usd"] > 0 for s in settles)
    assert d.spent_usd == pytest.approx(3 * worst)


def test_connection_error_then_success(tmp_path):
    n = {"i": 0}

    def flaky(*_):
        n["i"] += 1
        if n["i"] == 1:
            raise ConnectionError("假的斷線")
        return {"ok": True}

    d = AiDispatcher(CFG, cache_dir=tmp_path, provider=FakeProvider(flaky, model="claude-opus-5-5"), job="j")
    task = _task(2)
    assert d.ask(task) == {"ok": True}
    settles = [r for r in _rows(tmp_path / "costs.jsonl") if r["kind"] == "settle"]
    assert [s["bill"] for s in settles] == ["reserved", "usage"]
    worst = B.worst_case_usd(B.estimate_input_tokens(task.system, task.text, None, task.schema), task.max_tokens, fallback_segments=1, cfg=CFG)
    assert d.spent_usd == pytest.approx(worst + (1000 * 4 + 200 * 20) / 1e6)


def test_unexpected_exception_is_billed_and_reraised(tmp_path):
    def boom(*_):
        raise RuntimeError("壞掉")

    d = AiDispatcher(CFG, cache_dir=tmp_path, provider=FakeProvider(boom), job="j")
    with pytest.raises(RuntimeError):
        d.ask(_task(3))
    assert [r["bill"] for r in _rows(tmp_path / "costs.jsonl") if r["kind"] == "settle"] == ["reserved"]


def test_fallback_segments_are_billed_per_model(tmp_path):
    def answer(*_):
        return Completion({"ok": True}, 900, 800, "claude-opus-4-8", "end_turn", 0.1, iterations=[
            {"type": "message", "model": "claude-opus-5-5", "input": 3000, "output": 50, "cache_write": 0, "cache_read": 0},
            {"type": "fallback_message", "model": "claude-opus-4-8", "input": 3000, "output": 800, "cache_write": 0, "cache_read": 2000},
        ])

    d = AiDispatcher(CFG, cache_dir=tmp_path, provider=FakeProvider(answer, model="claude-opus-5-5"), job="j")
    assert d.ask(_task(4)) == {"ok": True}
    settle = [r for r in _rows(tmp_path / "costs.jsonl") if r["kind"] == "settle"][0]
    assert settle["usd"] == pytest.approx((3000 * 4 + 50 * 20 + 3000 * 5 + 800 * 25 + 2000 * 0.5) / 1e6)
    assert settle["input"] == 6000 and settle["cache_read"] == 2000 and settle["model"] == "claude-opus-4-8"


def test_hundred_calls_never_exceed_the_limit(tmp_path):
    """連續 100 次呼叫：每次都照最壞情況預扣，記帳總額永遠 ≤ 上限；用到上限之後就不再呼叫。"""
    limit = 0.5

    def heavy(system, text, image, schema):  # 每次都用到滿：輸入照估計、輸出用滿 max_tokens（還有一段備援）
        est = B.estimate_input_tokens(system, text, image, schema)
        return Completion({"ok": True}, est, 1000, "claude-opus-5-5", "end_turn", 0.0, iterations=[
            {"model": "claude-opus-5-5", "input": est, "output": 1000}, {"model": "claude-opus-4-8", "input": est, "output": 1000}])

    fake = FakeProvider(heavy, model="claude-opus-5-5")
    d = AiDispatcher({**CFG, "max_cost_per_document_usd": limit, "max_calls_per_page": 1000}, cache_dir=tmp_path, provider=fake, job="j")
    answered = 0
    for i in range(100):
        if d.ask(_task(i, page=i % 3)) is not None:
            answered += 1
        assert d.spent_usd <= limit + 1e-9
    assert 0 < answered < 100 and len(fake.calls) == answered
    total = sum(r["usd"] for r in _rows(tmp_path / "costs.jsonl") if r["kind"] == "settle")
    assert total <= limit + 1e-9
    log = [json.loads(x) for x in (tmp_path / "calls.jsonl").read_text(encoding="utf-8").splitlines()]
    assert sum(1 for x in log if x.get("skipped") == "budget_hit:per_document") == 100 - answered


def test_concurrent_pipelines_share_one_ledger(tmp_path):
    """兩個分派器（像兩個 Pipeline 同時跑同一份工作）＋8 條執行緒，一共 100 次呼叫：總額仍 ≤ 上限。"""
    limit = 0.3
    cfg = {**CFG, "max_cost_per_document_usd": limit, "max_calls_per_page": 1000}

    def mixed(system, text, image, schema):
        time.sleep(0.002)
        if text.endswith("7 題"):
            raise TimeoutError("逾時")
        return {"ok": True}

    ds = [AiDispatcher(cfg, cache_dir=tmp_path, provider=FakeProvider(mixed, model="claude-opus-5-5"), job="j") for _ in range(2)]
    errors = []

    def worker(k):
        try:
            for i in range(k, 100, 8):
                ds[i % 2].ask(_task(i, page=i))
        except Exception as e:  # pragma: no cover
            errors.append(e)

    threads = [threading.Thread(target=worker, args=(k,)) for k in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    rows = _rows(tmp_path / "costs.jsonl")
    reserved = {r["id"] for r in rows if r["kind"] == "reserve"}
    settled = {r["id"] for r in rows if r["kind"] == "settle"}
    assert reserved == settled  # 每一筆預扣都結算了
    assert sum(r["usd"] for r in rows if r["kind"] == "settle") <= limit + 1e-9
    assert B.CostLedger(tmp_path / "costs.jsonl").spent(job="j") <= limit + 1e-9


_HOLDER = """
import fcntl, os, sys, time
fd = os.open(sys.argv[1], os.O_RDWR | os.O_CREAT, 0o600)
fcntl.flock(fd, fcntl.LOCK_EX)
print("held", flush=True)
time.sleep(float(sys.argv[2]))
"""


def test_busy_cost_lock_skips_the_call_within_200ms(tmp_path):
    """另一個程序拿著 costs.lock：流水線等不到 200 毫秒就放棄這次呼叫（不卡轉檔），什麼都不寫進帳本。"""
    lock = tmp_path / "costs.lock"
    holder = subprocess.Popen([sys.executable, "-c", _HOLDER, str(lock), "5"], stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "held"
        fake = FakeProvider(_ok, model="claude-opus-5-5")
        d = AiDispatcher(CFG, cache_dir=tmp_path, provider=fake, job="j")
        t0 = time.monotonic()
        assert d.ask(_task(5)) is None
        elapsed = time.monotonic() - t0
        print(f"\n帳本鎖被佔住時放棄呼叫花了 {elapsed * 1000:.0f} 毫秒")
        assert elapsed < 0.2 and fake.calls == []
        assert not (tmp_path / "costs.jsonl").exists()
        log = [json.loads(x) for x in (tmp_path / "calls.jsonl").read_text(encoding="utf-8").splitlines()]
        assert log[-1]["skipped"] == "budget_lock_busy"
    finally:
        holder.kill()
        holder.wait()
    # 鎖放開之後照常
    assert d.ask(_task(5)) == {"ok": True}


def test_settle_still_writes_when_lock_stays_busy(tmp_path, monkeypatch):
    """結算等不到鎖也照樣寫（一次附加一整列），不會漏記。"""
    monkeypatch.setattr(B, "SETTLE_WAIT_S", 0.05)
    led = B.CostLedger(tmp_path / "costs.jsonl")
    r = led.reserve(purpose="pipeline:x", usd=0.1, job="j")
    holder = subprocess.Popen([sys.executable, "-c", _HOLDER, str(tmp_path / "costs.lock"), "5"], stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "held"
        assert led.settle(r, None, bill="reserved") == pytest.approx(0.1)
    finally:
        holder.kill()
        holder.wait()
    assert [x["kind"] for x in _rows(tmp_path / "costs.jsonl")] == ["reserve", "settle"]


def test_ledger_has_no_document_text(tmp_path):
    d = AiDispatcher(CFG, cache_dir=tmp_path, provider=FakeProvider(_ok, model="claude-opus-5-5"), job="j")
    for i in range(3):
        d.ask(_task(i))
    text = (tmp_path / "costs.jsonl").read_text(encoding="utf-8")
    assert SECRET_TEXT not in text and "系統提示" not in text


def test_page_call_cap_with_cache_dir_does_not_hang(tmp_path):
    """每頁呼叫次數到了：記一行 skipped=budget 就回 None（以前寫紀錄跟數次數用同一把鎖，會卡死）。"""
    fake = FakeProvider(_ok, model="claude-opus-5-5")
    d = AiDispatcher(CFG, cache_dir=tmp_path, provider=fake, job="j")
    results = []
    t = threading.Thread(target=lambda: results.extend(d.ask(_task(i, page=0)) for i in range(4)), daemon=True)
    t.start()
    t.join(10)
    assert not t.is_alive(), "卡住了"
    assert results == [{"ok": True}, {"ok": True}, None, None] and len(fake.calls) == 2
    log = [json.loads(x) for x in (tmp_path / "calls.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [x.get("skipped") for x in log[-2:]] == ["budget", "budget"]


def test_existing_per_document_zero_limit_still_blocks():
    d = AiDispatcher({**CFG, "max_cost_per_document_usd": 0.0}, cache_dir=None, provider=FakeProvider(_ok))
    assert d.ask(_task(0)) is None


# ====================================================================== 真的供應商（不連網：換掉 SDK 的用戶端）


class _FakeMessages:
    def __init__(self, behaviour):
        self.behaviour = behaviour
        self.calls = 0

    def create(self, **kw):
        self.calls += 1
        return self.behaviour(kw)


class _FakeClient:
    def __init__(self, behaviour):
        from types import SimpleNamespace

        self.messages = _FakeMessages(behaviour)
        self.beta = SimpleNamespace(messages=self.messages)


def _provider_with(behaviour) -> AnthropicProvider:
    p = AnthropicProvider(model="claude-opus-5-5")
    p._client = _FakeClient(behaviour)
    return p


def test_anthropic_sdk_retries_are_off(monkeypatch):
    import anthropic

    seen = {}

    class Spy:
        def __init__(self, **kw):
            seen.update(kw)

    monkeypatch.setattr(anthropic, "Anthropic", Spy)
    AnthropicProvider()._get()
    assert seen["max_retries"] == 0


def test_anthropic_errors_are_marked_for_billing():
    import anthropic
    import httpx2

    req = httpx2.Request("POST", "https://api.invalid/v1/messages")

    def raise_(e):
        def f(_):
            raise e

        return f

    def status(code):
        return anthropic.APIStatusError("x", response=httpx2.Response(code, request=req), body=None)

    cases = [
        (anthropic.APITimeoutError(request=req), "reserved"),
        (anthropic.APIConnectionError(request=req), "reserved"),
        (status(500), "reserved"),
        (status(529), "reserved"),
        (status(408), "reserved"),
        (anthropic.RateLimitError("x", response=httpx2.Response(429, request=req), body=None), "none"),
        (status(400), "none"),
    ]
    for exc, bill in cases:
        c = _provider_with(raise_(exc)).complete("s", "t", None, {"type": "object"}, 100)
        assert c.data is None and c.bill == bill, (type(exc).__name__, c.bill)


def test_anthropic_full_usage_and_iterations():
    from types import SimpleNamespace as NS

    def ok(_):
        usage = NS(input_tokens=100, output_tokens=50, cache_creation_input_tokens=30, cache_read_input_tokens=1000,
                   cache_creation=NS(ephemeral_5m_input_tokens=10, ephemeral_1h_input_tokens=20),
                   iterations=[NS(type="message", model="claude-opus-5-5", input_tokens=2000, output_tokens=5, cache_creation_input_tokens=0, cache_read_input_tokens=0, cache_creation=None),
                               NS(type="fallback_message", model="claude-opus-4-8", input_tokens=100, output_tokens=50, cache_creation_input_tokens=30, cache_read_input_tokens=1000,
                                  cache_creation=NS(ephemeral_5m_input_tokens=10, ephemeral_1h_input_tokens=20))])
        return NS(usage=usage, stop_reason="end_turn", model="claude-opus-4-8", content=[NS(type="text", text='{"ok": true}')])

    c = _provider_with(ok).complete("s", "t", None, {"type": "object"}, 100)
    assert c.data == {"ok": True} and c.bill == "usage" and c.model == "claude-opus-4-8"
    assert (c.input_tokens, c.output_tokens, c.cache_write_tokens, c.cache_read_tokens, c.cache_write_1h_tokens) == (100, 50, 30, 1000, 20)
    assert [it["model"] for it in c.iterations] == ["claude-opus-5-5", "claude-opus-4-8"]
    assert c.iterations[1]["cache_write_1h"] == 20


def test_ledger_module_is_engine_safe():
    """budget.py 屬於引擎：只用標準函式庫與 mortise.ai，不可以 import mortise.learn。"""
    import ast

    tree = ast.parse(Path(B.__file__).read_text(encoding="utf-8"))
    mods = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            mods.add("." * node.level + (node.module or ""))
    assert not any(m.startswith("mortise") or (m.startswith(".") and m.strip(".")) for m in mods), mods  # 只用標準函式庫
    out = subprocess.run([sys.executable, "-c", "import sys, mortise.ai.budget; print(any(m.startswith('mortise.learn') for m in sys.modules))"],
                         capture_output=True, text=True, cwd=Path(__file__).resolve().parents[1], env={**os.environ})
    assert out.stdout.strip() == "False"


# ====================================================================== 審查 F3、F5、F6


@pytest.mark.parametrize("usage", [None, [], [B.Usage("claude-opus-5-5")], [B.Usage("claude-opus-5-5"), B.Usage("claude-opus-4-8")]])
def test_usage_bill_without_tokens_settles_at_the_reserved_amount(tmp_path, usage):
    """說是照用量結算、卻沒有用量或每段都是 0 token：不可以記成 0 元，照預扣金額結算（bill="reserved"、reason="empty_usage"）。"""
    led = B.CostLedger(tmp_path / "c.jsonl")
    r = led.reserve(purpose="pipeline:x", usd=0.2, job="j")
    assert led.settle(r, usage, bill="usage") == pytest.approx(0.2)
    row = _rows(tmp_path / "c.jsonl")[-1]
    assert (row["kind"], row["bill"], row["reason"]) == ("settle", "reserved", "empty_usage") and row["usd"] == pytest.approx(0.2)
    assert led.spent(job="j") == pytest.approx(0.2)


def test_sdk_response_without_usage_is_not_free(tmp_path):
    """真的供應商回應裡沒有用量（usage 是 None、缺欄位、各段全是 0）：帳本照預扣金額結算，calls.jsonl 記一筆 empty_usage。"""
    from types import SimpleNamespace as NS

    usages = {
        "none": None,
        "zero": NS(input_tokens=0, output_tokens=0),
        "missing": NS(),
        "iterations_zero": NS(input_tokens=500, output_tokens=50, iterations=[NS(type="message", model=None, input_tokens=0, output_tokens=0)]),
    }
    for name, usage in usages.items():
        p = _provider_with(lambda _, u=usage: NS(usage=u, stop_reason="end_turn", model="claude-opus-5-5", content=[NS(type="text", text='{"ok": true}')]))
        p.available = lambda: True
        d = AiDispatcher(CFG, cache_dir=tmp_path / name, provider=p, job="j")
        assert d.ask(_task(1)) == {"ok": True}  # 回答照用
        rows = _rows(tmp_path / name / "costs.jsonl")
        reserve = next(x for x in rows if x["kind"] == "reserve")
        settle = next(x for x in rows if x["kind"] == "settle")
        assert settle["usd"] == pytest.approx(reserve["usd"]) and settle["usd"] > 0, name
        assert settle["bill"] == "reserved" and settle["reason"] == "empty_usage", name
        log = [json.loads(x) for x in (tmp_path / name / "calls.jsonl").read_text(encoding="utf-8").splitlines()]
        assert any(x.get("event") == "empty_usage" for x in log), name


def test_renamed_job_folder_keeps_its_per_document_total(tmp_path, monkeypatch):
    """指令列的帳本是 <工作>/ai/costs.jsonl，列上記的工作編號是資料夾名稱。把工作資料夾改名或搬家之後，
    每份文件的累計不可以歸零（審查 F5）。伺服器的共用帳本仍然按工作編號分開算（見上面的 test_reserve_refuses...）。"""
    monkeypatch.setattr("mortise.ai.dispatcher.make_provider", lambda cfg: FakeProvider(_ok, model="claude-opus-5-5"))
    one = (1000 * 4 + 200 * 20) / 1e6
    big = _task(99, max_tokens=4000)
    worst_big = B.worst_case_usd(B.estimate_input_tokens(big.system, big.text, None, big.schema), big.max_tokens, fallback_segments=1)
    data = copy.deepcopy(Config.load().data)
    data["ai"]["max_cost_per_document_usd"] = worst_big + 1.5 * one
    data["ai"]["retry_backoff_s"] = 0
    cfg = Config(data)
    job = tmp_path / "job-abc"
    for i in range(3):
        assert Pipeline(job, cfg=cfg)._ai().ask(_task(i, max_tokens=500)) == {"ok": True}
    moved = tmp_path / "elsewhere" / "job-renamed"
    moved.parent.mkdir()
    os.rename(job, moved)
    ai = Pipeline(moved, cfg=cfg)._ai()
    assert ai.job == "job-renamed"
    assert ai.spent_usd == pytest.approx(3 * one)  # 以前是 0：列上記的是舊資料夾名稱
    assert ai.ask(big) is None  # 累計沒有歸零：照樣擋
    log = [json.loads(x) for x in (moved / "ai" / "calls.jsonl").read_text(encoding="utf-8").splitlines()]
    assert log[-1]["skipped"] == "budget_hit:per_document"


def test_ledger_write_error_during_the_call_does_not_fail_the_stage(tmp_path, caplog):
    """呼叫 Claude 的時候磁碟滿了或帳本變得寫不進去：結算不丟例外、付了錢的回答照用；
    結算列先留在記憶體（照樣算進累計），下次預扣時補寫進檔案（審查 F6）。
    （這裡用「把帳本檔換成資料夾」造出真的 OSError：測試以 root 跑，改權限擋不住。）"""
    import logging
    import shutil

    ai_dir = tmp_path / "ai"
    ledger = ai_dir / "costs.jsonl"
    saved = tmp_path / "saved.jsonl"

    def during_call(*_):
        shutil.move(ledger, saved)  # 帳本檔不見了，同名的變成資料夾：附加一列會 IsADirectoryError
        ledger.mkdir()
        return {"ok": True}

    d = AiDispatcher(CFG, cache_dir=ai_dir, provider=FakeProvider(during_call, model="claude-opus-5-5"), job="j")
    caplog.set_level(logging.WARNING)
    assert d.ask(_task(1, max_tokens=500)) == {"ok": True}  # 以前：OSError 一路丟進③④，整個轉檔失敗
    assert any("花費帳本寫不進去" in r.getMessage() for r in caplog.records)
    one = (1000 * 4 + 200 * 20) / 1e6
    assert len(d.costs._pending) == 1 and d.costs._pending[0][0]["usd"] == pytest.approx(one)
    # 帳本恢復可寫：下一次預扣先把那一列補寫進去
    ledger.rmdir()
    shutil.move(saved, ledger)
    d.provider = FakeProvider(_ok, model="claude-opus-5-5")
    assert d.ask(_task(2, max_tokens=500)) == {"ok": True}
    rows = _rows(ledger)
    assert [x["kind"] for x in rows] == ["reserve", "settle", "reserve", "settle"]
    assert not d.costs._pending and B.CostLedger(ledger).spent() == pytest.approx(2 * one)


def test_lock_file_unwritable_at_settle_keeps_row_in_memory(tmp_path):
    """連鎖檔都開不了（例如帳本資料夾被換掉）：結算照樣回傳金額、列留在記憶體，spent() 照算。"""
    led = B.CostLedger(tmp_path / "ai" / "costs.jsonl")
    r = led.reserve(purpose="pipeline:x", usd=0.2, job="j")
    led.lock = tmp_path / "ai" / "costs.jsonl" / "nested" / "costs.lock"  # 父路徑是檔案：mkdir 丟 NotADirectoryError
    assert led.settle(r, [B.Usage("claude-opus-5-5", input=1000, output=100)], bill="usage") == pytest.approx(0.006)
    assert len(led._pending) == 1 and led.spent(job="j") == pytest.approx(0.006)
