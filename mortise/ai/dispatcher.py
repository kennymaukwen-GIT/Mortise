"""AI 調度器：所有大型 AI 呼叫的唯一入口。

負責：
- 編號標記圖（見 marks.py）與問題的組合，送給供應商（見 providers.py）。
- 強制結構化回答（JSON 綱要），再用每個任務自己的 validate() 檢查合法性：編號存在、沒有重複、沒有遺漏、
  標籤在允許的清單中。不合法就把錯誤告訴模型重問一次；仍不合法就放棄（回傳 None），呼叫端沿用規則的結果。
- 快取：同一張圖、同一個問題、同一個模型與提示詞版本，只問一次（重跑流水線不重複花錢）。
- 額度：每頁最多幾次；花費一律記在花費帳本（budget.py）：呼叫前先預扣最壞情況，扣了會超過上限就不問，
  回來後照實際用量結算；逾時、連線錯誤照預扣金額結算。帳本存在檔案裡，同一份工作重建幾次 Pipeline 都接著算。
- 重試：SDK 的自動重送關掉了；逾時、連線錯誤、伺服器錯誤由這裡自己重送（最多再 2 次，跟以前 SDK 的次數相同），
  每次重送前再預扣一次。
- 紀錄：每次呼叫寫一行到 calls.jsonl（任務、模型、token 數、成本、是否合法、耗時），不記錄影像內容。
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from .budget import CostLedger, Limits, Usage, empty_usage, estimate_input_tokens, worst_case_usd
from .providers import Completion, NullProvider, Provider, ReplayProvider, make_provider

# 逾時、連線錯誤、伺服器錯誤時自己重送幾次（以前是 SDK 的 max_retries=2）
TRANSPORT_RETRIES = 2
# 重送前等多久（秒）：第一次 0.5、第二次 1.0（跟 SDK 的退避差不多）；設定檔可用 retry_backoff_s 改（測試設 0）
RETRY_BACKOFF_S = 0.5
PROVIDER_RECORD = "provider.json"  # 工作資料夾 ai/ 底下：上一次跑的時候用的是哪個供應商、哪個模型（回放模式要用）


@dataclass
class AiTask:
    name: str  # 任務名稱，例如 "structure.roles_order"
    prompt_version: str  # 提示詞版本：改提示詞就加一，快取自動失效
    system: str
    text: str
    schema: dict
    validate: Callable[[dict], Optional[str]]  # 回傳 None 表示合法，否則回傳錯誤說明
    image_png: Optional[bytes] = None
    page_index: Optional[int] = None
    max_tokens: int = 4000
    meta: dict = field(default_factory=dict)


def _usage_of(c: Completion) -> list[Usage]:
    """回答的完整用量：有各段（備援）就一段一段算，沒有就用頂層的用量。"""
    if c.iterations:
        return [
            Usage(model=str(it.get("model") or c.model), input=int(it.get("input") or 0), output=int(it.get("output") or 0),
                  cache_write=int(it.get("cache_write") or 0), cache_read=int(it.get("cache_read") or 0), cache_write_1h=int(it.get("cache_write_1h") or 0))
            for it in c.iterations
        ]
    return [Usage(model=c.model, input=c.input_tokens, output=c.output_tokens, cache_write=c.cache_write_tokens, cache_read=c.cache_read_tokens, cache_write_1h=c.cache_write_1h_tokens)]


class AiDispatcher:
    """costs 為 None 且有 cache_dir：用 <cache_dir>/costs.jsonl 當這份工作的帳本（只有每份文件的上限）；
    兩者都沒有：只放在記憶體的帳本。明確傳進來的 provider（例如測試的 FakeProvider）照用；環境變數只影響 make_provider()。
    job：記進帳本的工作編號（每份文件的上限按它加總）；origin："owner" 或 "lan"（區網的每日上限按它算）。"""

    def __init__(self, cfg: dict, cache_dir: Optional[Path] = None, provider: Optional[Provider] = None, *,
                 costs: Optional[CostLedger] = None, job: Optional[str] = None, origin: str = "owner"):
        self.cfg = cfg
        self.cache_dir = Path(cache_dir) if cache_dir else None
        if self.cache_dir:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
        if provider is None:
            provider = self._replay_as_recorded(make_provider(cfg))
        self.provider = provider
        if costs is None:
            limit = cfg.get("max_cost_per_document_usd", 0.5)
            limits = Limits(per_document_usd=None if limit is None else float(limit))
            # 自己建的帳本只屬於這份工作：每份文件的上限加總整本帳（工作資料夾改名或搬家，累計也不歸零）
            costs = (CostLedger(self.cache_dir / "costs.jsonl", self.cache_dir / "costs.lock", limits, single_job=True) if self.cache_dir
                     else CostLedger(None, None, limits, single_job=True))
        self.costs = costs
        self.job = job
        self.origin = origin
        self.page_calls: dict[tuple, int] = {}  # （頁碼、任務）→ 次數：每個 AI 使用點各自有每頁的額度
        self.lock = threading.Lock()  # 保護每頁呼叫次數
        self._log_lock = threading.Lock()  # 保護 calls.jsonl（分開一把：拿著 self.lock 時也要能寫紀錄，以前同一把會卡死）
        self._record_provider()

    # ---------- 回放模式：照原工作當時的供應商狀態 ----------
    def _replay_as_recorded(self, p: Provider) -> Provider:
        """回放供應商預設的名稱與模型照設定檔；如果這份工作上一次跑的時候有記下供應商，就照記下的：
        當時用了哪個名稱與模型，③④的快取鍵與已存的回答才對得上；當時根本沒用 AI，就照樣當作沒有 AI，
        ③④的快取照樣命中（不然「說自己可用」反而讓③④整個重算）。"""
        if not getattr(p, "replay", False) or not self.cache_dir:
            return p
        try:
            rec = json.loads((self.cache_dir / PROVIDER_RECORD).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return p
        if not isinstance(rec, dict):
            return p
        if rec.get("enabled") is False:
            return NullProvider()
        if rec.get("name") and rec.get("model"):
            return ReplayProvider(name=str(rec["name"]), model=str(rec["model"]))
        return p

    def _record_provider(self) -> None:
        if not self.cache_dir or getattr(self.provider, "replay", False):
            return  # 回放不改紀錄：紀錄要一直是「原本那一次」的狀態
        rec = {"name": self.provider.name, "model": self.provider.model, "enabled": self.enabled}
        path = self.cache_dir / PROVIDER_RECORD
        try:
            if path.exists() and json.loads(path.read_text(encoding="utf-8")) == rec:
                return
            tmp = path.with_name(path.name + f".tmp{threading.get_ident()}")
            tmp.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
            tmp.replace(path)
        except (OSError, ValueError):
            pass

    @property
    def enabled(self) -> bool:
        return not isinstance(self.provider, NullProvider) and self.provider.available()

    def feature(self, name: str) -> bool:
        """某個 AI 使用點是否開啟（設定檔 [ai] 中的開關）。"""
        return self.enabled and bool(self.cfg.get(name, True))

    @property
    def spent_usd(self) -> float:
        """這份工作到目前為止花的錢（從帳本加總，不會因為重建 Pipeline 而歸零；還沒結算的預扣也算進去）。
        沒有給工作編號、或帳本只屬於這份工作（單次指令列的 <工作>/ai/costs.jsonl）時，就是這本帳的總額。"""
        return self.costs.spent(job=None if getattr(self.costs, "single_job", False) else self.job)

    # ---------- 額度與成本 ----------
    def _page_ok(self, page: Optional[int], task: str) -> bool:
        return self.page_calls.get((page, task), 0) < int(self.cfg.get("max_calls_per_page", 3))

    def _fallback_segments(self) -> int:
        fb = getattr(self.provider, "fallbacks", self.cfg.get("fallbacks", "default"))
        return 1 if fb else 0

    # ---------- 快取 ----------
    def _key(self, task: AiTask) -> str:
        h = hashlib.sha256()
        for part in (self.provider.name, self.provider.model, task.name, task.prompt_version, task.system, task.text, json.dumps(task.schema, sort_keys=True)):
            h.update(part.encode("utf-8"))
            h.update(b"\0")
        if task.image_png is not None:
            h.update(hashlib.sha256(task.image_png).digest())
        return h.hexdigest()[:32]

    def _cache_get(self, key: str) -> Optional[dict]:
        if not self.cache_dir:
            return None
        path = self.cache_dir / f"{key}.json"
        if path.exists():
            try:
                return json.loads(path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                return None
        return None

    def _cache_put(self, key: str, data: dict) -> None:
        if self.cache_dir:
            try:
                (self.cache_dir / f"{key}.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            except OSError:
                pass  # 存不進快取（磁碟滿了）：這次的回答照用，只是下次要重問

    def _log(self, record: dict) -> None:
        if self.cache_dir:
            try:
                with self._log_lock, (self.cache_dir / "calls.jsonl").open("a", encoding="utf-8") as f:
                    f.write(json.dumps(record, ensure_ascii=False) + "\n")
            except OSError:
                pass  # 紀錄寫不進去（磁碟滿了）不可以讓轉檔失敗

    # ---------- 一次呼叫（含預扣、結算、自己的重送） ----------
    def _call(self, task: AiTask, text: str, attempt: int) -> Optional[Completion]:
        """預扣 → 呼叫 → 結算。逾時、連線錯誤、伺服器錯誤（bill == "reserved"）時，再預扣一次後重送，最多 TRANSPORT_RETRIES 次。
        預扣不成（超過上限、帳本鎖被佔住）→ 不呼叫、回 None。"""
        est = estimate_input_tokens(task.system, text, task.image_png, task.schema)
        usd = worst_case_usd(est, task.max_tokens, fallback_segments=self._fallback_segments(), cfg=self.cfg)
        purpose = f"pipeline:{task.name}"
        backoff = float(self.cfg.get("retry_backoff_s", RETRY_BACKOFF_S))
        c: Optional[Completion] = None
        for retry in range(TRANSPORT_RETRIES + 1):
            r = self.costs.reserve(purpose=purpose, usd=usd, job=self.job, origin=self.origin, model=self.provider.model)
            if not r.ok:
                skipped = "budget_lock_busy" if r.reason == "lock_busy" else f"budget_hit:{r.reason}"
                self._log({"t": time.time(), "task": task.name, "skipped": skipped, "page": task.page_index, "attempt": attempt, "retry": retry})
                return None
            try:
                c = self.provider.complete(task.system, text, task.image_png, task.schema, task.max_tokens)
            except BaseException:
                self.costs.settle(r, None, bill="reserved", cfg=self.cfg)  # 不知道有沒有送出：照預扣算
                raise
            usage = _usage_of(c)
            cost = self.costs.settle(r, usage, bill=c.bill, cfg=self.cfg)
            problem = c.error or (task.validate(c.data) if c.data is not None else "沒有回答")
            if c.bill == "usage" and empty_usage(usage):
                self._log({"t": time.time(), "task": task.name, "page": task.page_index, "event": "empty_usage",
                           "note": "供應商沒有回用量，這次照預扣金額結算"})
            self._log({
                "t": time.time(), "task": task.name, "page": task.page_index, "model": c.model, "attempt": attempt, "retry": retry,
                "input_tokens": c.input_tokens, "output_tokens": c.output_tokens,
                "cache_write_tokens": c.cache_write_tokens, "cache_read_tokens": c.cache_read_tokens, "segments": len(c.iterations) or 1,
                "cost_usd": round(cost, 6), "bill": c.bill, "latency_s": round(c.latency_s, 3), "stop_reason": c.stop_reason,
                "valid": problem is None, "problem": problem,
            })
            if c.bill != "reserved" or retry >= TRANSPORT_RETRIES:
                return c
            if backoff > 0:
                time.sleep(backoff * (2 ** retry))
        return c

    # ---------- 主流程 ----------
    def ask(self, task: AiTask) -> Optional[dict]:
        """問一個問題。回傳合法的回答，或 None（AI 不可用、超出額度、回答一直不合法）。"""
        if not self.enabled:
            return None
        key = self._key(task)
        cached = self._cache_get(key)
        if cached is not None and task.validate(cached) is None:
            self._log({"t": time.time(), "task": task.name, "cached": True, "page": task.page_index})
            return cached
        if getattr(self.provider, "replay", False):
            # 回放模式：只用工作資料夾裡已存的回答，查不到就當作沒有 AI（不預扣、不呼叫、不記花費）
            self._log({"t": time.time(), "task": task.name, "skipped": "replay", "page": task.page_index})
            return None
        text = task.text
        for attempt in range(2):
            with self.lock:
                if not self._page_ok(task.page_index, task.name):
                    self._log({"t": time.time(), "task": task.name, "skipped": "budget", "page": task.page_index})
                    return None
                key2 = (task.page_index, task.name)
                self.page_calls[key2] = self.page_calls.get(key2, 0) + 1
            c = self._call(task, text, attempt)
            if c is None:
                return None  # 超過花費上限或帳本鎖被佔住：不呼叫
            problem = c.error or (task.validate(c.data) if c.data is not None else "沒有回答")
            if problem is None:
                self._cache_put(key, c.data)
                return c.data
            if c.data is None:
                return None  # 拒答、截斷、連線錯誤：不重問
            text = task.text + f"\n\n上一次的回答不合法：{problem}\n請修正後重新回答，只能使用題目中出現的編號。"
        return None

    def summary(self) -> dict[str, Any]:
        return {"enabled": self.enabled, "provider": self.provider.name, "model": self.provider.model, "calls": sum(self.page_calls.values()), "spent_usd": round(self.spent_usd, 4)}
