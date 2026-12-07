"""學習系統的設定檔 <學習資料夾>/learn.toml（規格 2.7）。

- 這個檔可以不存在：不存在就全部用下面的內建預設。
- 它不進引擎版本、不進 Config：改這裡的任何值，轉檔結果與引擎版本都不變（規格 2.6）。
- **關卡的數字不在這裡**：寫死在評測站的 mortise/learn/gate.py。learn.toml 的 [gate] 段落原樣交給 gate.py，
  它只接受「調得更嚴」的值，調鬆一律無效並記事件（gate_override_ignored）。
- 讀檔永遠不丟例外：缺的鍵用預設；型別錯、值不合理、看不懂的段落或鍵 → 那一個鍵用預設，並在 warnings 記一句白話說明；
  整個檔讀不懂（TOML 語法錯）→ 全部用預設並記一句說明。

下面每個預設值都是（初始值），依據是規格 2.7 的 learn.toml 內建預設與 3.7、6.4 的花費上限；
規格 9.2 的開放問題在創辦人回覆前一律用規格的預設（擁有者只預設開「拿去學」；上限學習每月 8、轉檔每月 15、區網每日 2 美元）。
"""

from __future__ import annotations

import math
import re
import tomllib
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from . import paths

_WINDOW = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)-([01]\d|2[0-3]):([0-5]\d)$")
_EFFORTS = ("low", "medium", "high", "xhigh", "max")


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)


class LearnSection(_Section):
    enabled: bool = True  # （初始值）false：不抄帳本、不跑夜間流程；已換上的模型照舊運作。依據：規格 2.7
    window: str = "01:00-06:00"  # （初始值）夜間流程偏好的時段（本機時間）。依據：規格 2.7、3.6
    idle_minutes: int = Field(30, ge=0)  # （初始值）這麼久沒有網頁請求與轉檔才算閒著。依據：規格 2.7、3.6
    require_ac_power: bool = True  # （初始值）用電池時不開始。依據：規格 2.7
    catch_up_days: int = Field(1, ge=0)  # （初始值）錯過時段超過這麼多天就補跑一次（只補一次）。依據：規格 2.7、3.6
    max_minutes: int = Field(60, ge=1)  # （初始值）夜間流程硬上限（分鐘）。依據：規格 2.7、3.6

    @field_validator("window")
    @classmethod
    def _window(cls, v: str) -> str:
        if not _WINDOW.match(v):
            raise ValueError("時段要寫成 HH:MM-HH:MM")
        return v


class ConsentSection(_Section):
    """只對「擁有者」生效；區網上傳一律預設全關（規格 3.5、6.1）。"""

    owner_learn: bool = True  # （初始值）拿去學（只有數字與編號）。依據：規格 2.7、3.5
    owner_keep_copy: bool = False  # （初始值）保留原檔副本。依據：規格 2.7、9.2 第 4 項的預設
    owner_cloud: bool = False  # （初始值）讓 Claude 看裁切小圖。依據：規格 2.7、9.2 第 3 項的預設
    retro_days: int = Field(30, ge=0)  # （初始值）幾天內可以補開同意（不得大於工作保留天數）。依據：規格 2.7


class ClaudeSection(_Section):
    model: str = "claude-opus-5-5"  # （初始值）依據：規格 2.7、3.7
    auditor_effort: str = "low"  # （初始值）依據：規格 3.7
    coach_effort: str = "medium"  # （初始值）依據：規格 3.7
    batch: bool = True  # （初始值）稽核題走 Batches API（半價）。依據：規格 2.7、3.7

    @field_validator("model")
    @classmethod
    def _model(cls, v: str) -> str:
        if not re.match(r"^[a-z0-9][a-z0-9.\-]{0,63}$", v):
            raise ValueError("模型名稱只能有小寫英數、點與減號")
        return v

    @field_validator("auditor_effort", "coach_effort")
    @classmethod
    def _effort(cls, v: str) -> str:
        if v not in _EFFORTS:
            raise ValueError(f"effort 只能是 {'、'.join(_EFFORTS)}")
        return v


def _usd(v: Any) -> float:
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise ValueError("金額要是 0 以上的有限數字") from None
    if not math.isfinite(f) or f < 0:
        raise ValueError("金額要是 0 以上的有限數字")
    return f


class BudgetSection(_Section):
    learn_daily_usd: float = 0.50  # （初始值）學習每天的 Claude 上限。依據：規格 2.7、6.4
    learn_monthly_usd: float = 8.00  # （初始值）學習每月上限。依據：規格 2.7、6.4、9.2 第 5 項的預設
    pipeline_monthly_usd: float = 15.00  # （初始值）轉檔本身每月總上限。依據：規格 2.7、6.4、9.2 第 5 項的預設
    lan_daily_usd: float = 2.00  # （初始值）區網上傳的轉檔每日總上限。依據：規格 2.7、6.4、9.2 第 5 項的預設

    @field_validator("*", mode="before")
    @classmethod
    def _money(cls, v: Any) -> float:
        if isinstance(v, bool):
            raise ValueError("金額不能是 true／false")
        return _usd(v)


class ShadowSection(_Section):
    min_jobs: int = Field(3, ge=1)  # （初始值）依據：規格 2.7、3.1 G4.1
    wait_days: int = Field(3, ge=0)  # （初始值）滿 3 天還不到 3 份，改用最近 10 份。依據：規格 2.7
    max_days: int = Field(14, ge=1)  # （初始值）影子超過這麼久才允許被新的挑戰者取代。依據：規格 2.7、3.4


class WatchSection(_Section):
    jobs: int = Field(20, ge=1)  # （初始值）滿 20 份同分組工作就轉正。依據：規格 2.7、3.4
    days: int = Field(14, ge=1)  # （初始值）或滿 14 天而且至少 min_jobs 份。依據：規格 2.7
    min_jobs: int = Field(10, ge=1)  # （初始值）依據：規格 2.7、11.2 第 9 條


class LedgerSection(_Section):
    keep_days: int = Field(365, ge=1)  # （初始值）帳本與墓碑的保存期限。依據：規格 2.4、6.3
    keep_copy_days: int = Field(365, ge=1)  # （初始值）「保留原檔副本」的期限。依據：規格 2.7、6.3


_SECTIONS: dict[str, type[_Section]] = {
    "learn": LearnSection, "consent": ConsentSection, "claude": ClaudeSection, "budget": BudgetSection,
    "shadow": ShadowSection, "watch": WatchSection, "ledger": LedgerSection,
}


class LearnSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    learn: LearnSection = Field(default_factory=LearnSection)
    consent: ConsentSection = Field(default_factory=ConsentSection)
    claude: ClaudeSection = Field(default_factory=ClaudeSection)
    budget: BudgetSection = Field(default_factory=BudgetSection)
    shadow: ShadowSection = Field(default_factory=ShadowSection)
    watch: WatchSection = Field(default_factory=WatchSection)
    ledger: LedgerSection = Field(default_factory=LedgerSection)
    gate: dict[str, float] = Field(default_factory=dict)  # learn.toml 的 [gate] 原樣（只准調嚴，由 gate.py 判斷）
    warnings: list[str] = Field(default_factory=list)  # 看不懂的段落或鍵、型別錯誤（該鍵用預設）


def defaults() -> LearnSettings:
    """全部用內建預設。"""
    return LearnSettings()


def _section(name: str, raw: Any, warnings: list[str]) -> _Section:
    cls = _SECTIONS[name]
    if not isinstance(raw, dict):
        warnings.append(f"learn.toml 的 [{name}] 不是一個段落，整段用預設值")
        return cls()
    good: dict[str, Any] = {}
    for key, value in raw.items():
        if key not in cls.model_fields:
            warnings.append(f"learn.toml 的 [{name}] 沒有 {key} 這個設定，略過")
            continue
        try:
            cls(**{key: value})  # 單獨驗這一個鍵：一個鍵壞了不連累別的鍵
            good[key] = value
        except ValidationError as e:
            default = cls.model_fields[key].default
            warnings.append(f"learn.toml 的 [{name}] {key} 值不合理（{_why(e)}），改用預設值 {default!r}")
    return cls(**good)


def _why(e: ValidationError) -> str:
    """把 pydantic 的錯誤說成白話：自己寫的檢查用自己的中文訊息，其他一律「型別不對或超出範圍」。"""
    errs = e.errors()
    if errs and str(errs[0].get("type", "")).startswith("value_error"):
        ctx = errs[0].get("ctx") or {}
        msg = str(ctx.get("error") or "")
        if msg:
            return msg
    return "型別不對或超出範圍"


def _gate(raw: Any, warnings: list[str]) -> dict[str, float]:
    if not isinstance(raw, dict):
        warnings.append("learn.toml 的 [gate] 不是一個段落，略過")
        return {}
    out: dict[str, float] = {}
    for key, value in raw.items():
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
            warnings.append(f"learn.toml 的 [gate] {key} 不是有限的數字，略過")
            continue
        out[str(key)] = float(value)
    return out


def parse(text: str) -> LearnSettings:
    """解析 learn.toml 的內容；永不丟例外。"""
    warnings: list[str] = []
    try:
        data = tomllib.loads(text)
    except (tomllib.TOMLDecodeError, TypeError, ValueError) as e:
        line = getattr(e, "lineno", None)
        where = f"（第 {line} 行附近）" if line else ""
        return LearnSettings(warnings=[f"learn.toml 讀不懂{where}，全部改用預設值"])
    parts: dict[str, Any] = {}
    for name, raw in data.items():
        if name in _SECTIONS:
            parts[name] = _section(name, raw, warnings)
        elif name == "gate":
            parts["gate"] = _gate(raw, warnings)
        else:
            warnings.append(f"learn.toml 沒有 [{name}] 這個段落，略過")
    s = LearnSettings(**parts, warnings=warnings)
    _cross_checks(s)
    return s


def _cross_checks(s: LearnSettings) -> None:
    """跨鍵的檢查（不合理就改回預設並記一句）。"""
    if s.watch.min_jobs > s.watch.jobs:
        s.warnings.append("learn.toml 的 [watch] min_jobs 大於 jobs，min_jobs 改成跟 jobs 一樣")
        s.watch.min_jobs = s.watch.jobs
    if s.budget.learn_daily_usd > s.budget.learn_monthly_usd:
        s.warnings.append("learn.toml 的 [budget] learn_daily_usd 大於 learn_monthly_usd；每日上限照填的值，但每月上限仍會先到")


def load(root: paths.Root = None) -> LearnSettings:
    """讀 <學習資料夾>/learn.toml。不存在 → 全預設；讀不到或壞檔 → 全預設並記 warnings。永不丟例外。"""
    f = paths.settings_file(root)
    try:
        text = f.read_text(encoding="utf-8")
    except FileNotFoundError:
        return LearnSettings()
    except (OSError, UnicodeDecodeError) as e:
        return LearnSettings(warnings=[f"learn.toml 讀不到（{type(e).__name__}），全部改用預設值"])
    return parse(text)


def retro_days_effective(s: LearnSettings, retention_days: Optional[float] = None) -> int:
    """補開同意的天數不得大於工作的保留天數（規格 2.7）：取兩者較小的。retention_days 為 None 時只看設定。"""
    if retention_days is None:
        return s.consent.retro_days
    return max(0, min(s.consent.retro_days, int(retention_days)))
