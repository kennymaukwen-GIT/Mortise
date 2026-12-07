"""設定檔：載入、覆寫、取版本雜湊。

Config 另外帶著這次執行用的模型組（models，規格 2.3）：預設是空的模型組，直接 Config(data) 建也一樣，
所以沒有學習系統時一切照舊。模型組不在 data 裡，不影響 key()、section() 與 -cfg；它進引擎版本的方式是 -dm（mortise/engine.py）。
Config.load() 永遠不讀 MORTISE_MODELS、active.json 或 learn.toml：誰要用模型，誰自己建模型組傳進來。"""

from __future__ import annotations

import hashlib
import json
import tomllib
from pathlib import Path
from typing import Any, Optional

from ..decide.model import EMPTY_MODELS, ModelSet

_DEFAULT = Path(__file__).with_name("default.toml")


class Config:
    def __init__(self, data: dict[str, Any], models: Optional[ModelSet] = None):
        self.data = data
        self.models: ModelSet = models if models is not None else EMPTY_MODELS

    def with_models(self, models: Optional[ModelSet]) -> "Config":
        """同一份 data、換一組模型的新 Config（None → 空的模型組）。key()、section() 的結果與原物件相同。"""
        return type(self)(self.data, models)

    @classmethod
    def load(cls, override: Path | None = None, models: Optional[ModelSet] = None) -> "Config":
        data = tomllib.loads(_DEFAULT.read_text(encoding="utf-8"))
        if override:
            extra = tomllib.loads(Path(override).read_text(encoding="utf-8"))
            for section, values in extra.items():
                if isinstance(values, dict) and isinstance(data.get(section), dict):
                    data[section].update(values)
                else:
                    data[section] = values
        return cls(data, models)

    def section(self, name: str) -> dict[str, Any]:
        return self.data.get(name, {})

    def key(self, *sections: str) -> str:
        """指定幾節設定的內容雜湊：設定沒變，快取就不失效。"""
        payload = {s: self.data.get(s, {}) for s in sections}
        return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]
