"""供應商轉接層：每個供應商一個類別，提供同一個 complete() 介面。更換供應商不必改任何階段。

AnthropicProvider 使用官方 anthropic SDK：
- 結構化輸出：output_config.format（json_schema），回答保證是符合綱要的 JSON。
- 拒答時的退路：server-side fallbacks（"default" 模式，依拒答類別自動改由其他模型回答）。
- 影像長邊上限 2576 px；超過就先縮圖（dispatcher 處理）。
- 資料保留：Claude Opus 5.5 可在零資料保留（ZDR）下使用；Fable 與 Mythos 系列需要 30 天資料保留。
  若服務承諾使用者文件不留存，組織需要 ZDR 安排，且不能改用批次處理（批次的資料保留不同）。
- SDK 的自動重送關掉（max_retries=0）：自動重送的錢記不到帳上。需要重試時由 dispatcher 先再預扣一次再重送。
- 回傳完整的用量（輸入、輸出、快取寫入、快取讀取；備援時每一段各自的模型與用量），花費帳本照這些結算。
  逾時、連線錯誤、伺服器錯誤（5xx）標成「以預扣金額結算」（bill="reserved"）：伺服器那邊可能已經算錢了。

兩個環境變數（在呼叫 make_provider() 的那一刻讀，不是 import 時）：
- MORTISE_AI=off：使用者的總開關。流水線與學習都不呼叫 Claude，什麼都不離開這台電腦；有沒有金鑰都一樣。
- MORTISE_PIPELINE_AI=off 或 replay：內部用，只管流水線。off → NullProvider；replay → 回放供應商：
  它說自己可用、模型名稱照設定檔，所以③④的快取鍵與原工作相同、快取照樣命中；分派器先查工作資料夾裡
  已存的回答（<工作>/ai/），查不到就當作沒有 AI（回到規則），絕不發出網路請求。
"""

from __future__ import annotations

import base64
import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional, Protocol


# 環境變數的值：這幾個表示「照常」；replay 表示回放；其他任何值（包括打錯字）一律當作關閉，寧可不花錢
_ON_VALUES = ("", "on", "1", "true", "yes")


def _env_mode(name: str) -> str:
    v = os.environ.get(name, "").strip().lower()
    if v in _ON_VALUES:
        return "on"
    if v == "replay":
        return "replay"
    return "off"


def claude_off() -> bool:
    """使用者的總開關 MORTISE_AI=off：流水線與學習都不可以呼叫 Claude。學習系統呼叫 Claude 之前也要問這裡。"""
    return _env_mode("MORTISE_AI") != "on"


def pipeline_ai_mode() -> str:
    """流水線用不用 Claude："on"（照設定與憑證）、"off"、"replay"。MORTISE_AI=off 時一律是 "off"。"""
    if claude_off():
        return "off"
    return _env_mode("MORTISE_PIPELINE_AI")


@dataclass
class Completion:
    data: Optional[dict]  # 解析後的 JSON；拒答、截斷或格式錯誤時為 None
    input_tokens: int
    output_tokens: int
    model: str
    stop_reason: str
    latency_s: float
    error: Optional[str] = None
    cache_write_tokens: int = 0  # 寫進快取的輸入 token（含 1 小時的部分）
    cache_read_tokens: int = 0
    iterations: list[dict] = field(default_factory=list)  # 備援時各段 {"model","input","output","cache_write","cache_read"}（可另有 "cache_write_1h"）
    bill: str = "usage"  # "usage"：照用量結算；"reserved"：逾時、連線錯誤、5xx，照預扣金額結算；"none"：確定沒有計費（4xx、沒有呼叫）
    cache_write_1h_tokens: int = 0  # cache_write_tokens 裡屬於 1 小時快取的部分（價格較高）


class Provider(Protocol):
    name: str
    model: str

    def available(self) -> bool: ...

    def complete(self, system: str, text: str, image_png: Optional[bytes], schema: dict, max_tokens: int) -> Completion: ...


class NullProvider:
    """沒有設定供應商或沒有憑證：所有呼叫直接回傳 None，流水線沿用規則的結果。"""

    name = "none"
    model = "none"

    def available(self) -> bool:
        return False

    def complete(self, system, text, image_png, schema, max_tokens) -> Completion:  # pragma: no cover
        return Completion(None, 0, 0, self.model, "unavailable", 0.0, "沒有可用的 AI 供應商", bill="none")


class ReplayProvider:
    """回放供應商（MORTISE_PIPELINE_AI=replay）：重跑一份已經跑過的工作，但絕不發出網路請求。

    它說自己可用、名稱與模型照設定檔，所以③④的 ai_key 與原工作相同、快取照樣命中；
    需要新回答時，分派器先查工作資料夾裡已存的回答（同一個名稱、模型、問題就是同一個快取鍵），
    查不到就呼叫這裡，這裡一律回失敗（不花錢、不預扣），呼叫端照現有的失敗處理回到規則。"""

    replay = True

    def __init__(self, name: str = "anthropic", model: str = "claude-opus-5-5"):
        self.name = name
        self.model = model

    def available(self) -> bool:
        return True

    def complete(self, system, text, image_png, schema, max_tokens) -> Completion:
        return Completion(None, 0, 0, self.model, "replay", 0.0, "回放模式不呼叫", bill="none")


class FakeProvider:
    """測試用：由一個函數根據問題產生回答。

    函數可以回傳 dict（回答）、None（當作拒答）、或一個 Completion（完全自訂，例如備援的各段用量）；
    丟 TimeoutError 或 ConnectionError 時，當作逾時或連線錯誤（bill="reserved"，跟真的供應商一樣）。"""

    name = "fake"

    def __init__(self, fn: Callable[[str, str, Optional[bytes], dict], Any], model: str = "fake-model"):
        self.fn = fn
        self.model = model
        self.calls: list[dict[str, Any]] = []

    def available(self) -> bool:
        return True

    def complete(self, system, text, image_png, schema, max_tokens) -> Completion:
        self.calls.append({"system": system, "text": text, "has_image": image_png is not None, "schema": schema})
        try:
            data = self.fn(system, text, image_png, schema)
        except TimeoutError as e:
            return Completion(None, 0, 0, self.model, "timeout", 0.01, f"逾時：{e}", bill="reserved")
        except ConnectionError as e:
            return Completion(None, 0, 0, self.model, "connection_error", 0.01, f"連線錯誤：{e}", bill="reserved")
        if isinstance(data, Completion):
            return data
        return Completion(data, 1000 + (2000 if image_png else 0), 200, self.model, "end_turn" if data is not None else "refusal", 0.01)


class AnthropicProvider:
    name = "anthropic"

    def __init__(self, model: str = "claude-opus-5-5", effort: str = "medium", timeout_s: float = 120.0, fallbacks: Optional[str] = "default"):
        self.model = model
        self.effort = effort
        self.timeout_s = timeout_s
        self.fallbacks = fallbacks
        self._client = None

    def available(self) -> bool:
        """有憑證才算可用：環境變數，或 `ant auth login` 存下的設定檔。"""
        try:
            import anthropic  # noqa: F401
        except ImportError:
            return False
        if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
            return True
        return (Path.home() / ".config" / "anthropic").exists()

    def _get(self):
        if self._client is None:
            import anthropic

            self._client = anthropic.Anthropic(timeout=self.timeout_s, max_retries=0)  # 不讓 SDK 自己重送：重送的錢記不到帳上
        return self._client

    def complete(self, system, text, image_png, schema, max_tokens) -> Completion:
        import anthropic

        content: list[dict] = []
        if image_png is not None:
            content.append({"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": base64.standard_b64encode(image_png).decode("ascii")}})
        content.append({"type": "text", "text": text})
        kwargs: dict[str, Any] = {
            "model": self.model,
            "max_tokens": max_tokens,
            "system": system,
            "messages": [{"role": "user", "content": content}],
            "output_config": {"effort": self.effort, "format": {"type": "json_schema", "schema": schema}},
        }
        if self.fallbacks:
            kwargs["betas"] = ["server-side-fallback-2026-07-01"]
            kwargs["fallbacks"] = self.fallbacks
        t0 = time.time()
        try:
            resp = self._get().beta.messages.create(**kwargs)
        except anthropic.APITimeoutError as e:  # 逾時（APIConnectionError 的子類別，要先接）
            return Completion(None, 0, 0, self.model, "timeout", time.time() - t0, f"逾時：{e}", bill="reserved")
        except anthropic.APIConnectionError as e:
            return Completion(None, 0, 0, self.model, "connection_error", time.time() - t0, str(e), bill="reserved")
        except anthropic.RateLimitError as e:  # 429：沒有開始處理，不計費
            return Completion(None, 0, 0, self.model, "rate_limited", time.time() - t0, f"rate limited: {e.message}", bill="none")
        except anthropic.APIStatusError as e:
            # 408（請求逾時）與 5xx：可能已經在算了，照預扣結算；其他 4xx（參數錯、沒權限…）沒有計費
            billed = e.status_code == 408 or e.status_code >= 500
            return Completion(None, 0, 0, self.model, "api_error", time.time() - t0, f"{e.status_code}: {e.message}", bill="reserved" if billed else "none")
        except anthropic.APIError as e:  # 回應收到了但讀不懂：當作已計費
            return Completion(None, 0, 0, self.model, "api_error", time.time() - t0, str(e), bill="reserved")
        latency = time.time() - t0
        usage = resp.usage
        stop = resp.stop_reason or ""
        data = None
        err = None
        if stop == "refusal":
            err = "模型拒答"
        elif stop == "max_tokens":
            err = "回答被截斷"
        else:
            text_out = next((b.text for b in resp.content if b.type == "text"), "")
            try:
                data = json.loads(text_out)
            except json.JSONDecodeError as e:
                err = f"回答不是 JSON：{e}"
        model = getattr(resp, "model", None) or self.model
        return Completion(
            data, int(getattr(usage, "input_tokens", 0) or 0), int(getattr(usage, "output_tokens", 0) or 0), model, stop, latency, err,
            cache_write_tokens=int(getattr(usage, "cache_creation_input_tokens", 0) or 0),
            cache_read_tokens=int(getattr(usage, "cache_read_input_tokens", 0) or 0),
            iterations=_iterations(usage, self.model),
            bill="usage",
            cache_write_1h_tokens=_write_1h(usage),
        )


def _write_1h(u: Any) -> int:
    cc = getattr(u, "cache_creation", None)
    return int(getattr(cc, "ephemeral_1h_input_tokens", 0) or 0) if cc is not None else 0


def _iterations(usage: Any, primary_model: str) -> list[dict]:
    """usage.iterations（備援、壓縮等每一段）→ 每段的模型與用量。官方說明：有這個欄位時它才是每一段的計費依據，
    頂層的 usage 只涵蓋最後回答的那一段。壓縮那一段沒有 model，算在主要模型上。"""
    out = []
    for it in getattr(usage, "iterations", None) or []:
        out.append({
            "type": str(getattr(it, "type", "") or ""),
            "model": str(getattr(it, "model", None) or primary_model),
            "input": int(getattr(it, "input_tokens", 0) or 0),
            "output": int(getattr(it, "output_tokens", 0) or 0),
            "cache_write": int(getattr(it, "cache_creation_input_tokens", 0) or 0),
            "cache_read": int(getattr(it, "cache_read_input_tokens", 0) or 0),
            "cache_write_1h": _write_1h(it),
        })
    return out


def make_provider(cfg: dict) -> Provider:
    """決定流水線用哪個供應商（只有這裡決定）。判斷順序：
    (1) MORTISE_AI=off → NullProvider（有沒有金鑰都一樣）；(2) [ai] enabled=false 或 provider="none" → NullProvider；
    (3) MORTISE_PIPELINE_AI=off → NullProvider；(4) MORTISE_PIPELINE_AI=replay → 回放供應商（不看憑證、不連網）；
    (5) 照舊：anthropic 有憑證才用。"""
    if claude_off():
        return NullProvider()
    kind = cfg.get("provider", "anthropic")
    if not cfg.get("enabled", True) or kind == "none":
        return NullProvider()
    mode = pipeline_ai_mode()
    if mode == "off":
        return NullProvider()
    if mode == "replay":
        return ReplayProvider(name=str(kind), model=str(cfg.get("model", "claude-opus-5-5")))
    if kind == "anthropic":
        p = AnthropicProvider(model=cfg.get("model", "claude-opus-5-5"), effort=cfg.get("effort", "medium"), timeout_s=float(cfg.get("timeout_s", 120)), fallbacks=cfg.get("fallbacks", "default") or None)
        return p if p.available() else NullProvider()
    return NullProvider()
