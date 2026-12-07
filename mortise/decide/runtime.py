"""判斷點的執行期：choose()、commit()、override()、note() 與追蹤收集器（規格 2.2、2.3）。

choose() 的規則（寫死在框架，所有判斷點相同）：
  1. 規則的答案永遠先算好（就是現在的程式），以 rule_choice 傳進來。
  2. 查這次執行的模型組裡，有沒有「這個判斷點 × 這個輸入分組」的模型。沒有 → by="rule"。
  3. 有 → 先做「沒看過的輸入」檢查（model.py 的範圍保護）：超出 → ood=True、by="rule"（模型的意見照樣算、照樣記）。
  4. 沒超出 → numpy 推論得到選擇與把握度；把握度 ≥ 這個模型在這個分組的門檻 tau → by="model"；否則 by="rule"（意見照樣記）。
  5. 推論過程任何例外 → 接住、回到規則、在這個判斷的 error 記 "model_error:<代碼>"。choose() 不會把例外丟進階段。

框架規定：判斷點的特徵只能依賴量測值與規則的答案，不可以依賴同一個判斷點其他單位的「模型答案」，
否則離線重放（影子、考卷）就不等於上線的行為。影子、考卷、離線重放一律呼叫 evaluate()。

收集器用 contextvars 存：每條執行緒各自獨立（轉檔的兩條工作執行緒互不干擾）。沒有收集器時（例如直接呼叫階段的函式），
choose() 一律回規則的答案，commit()、override()、note() 什麼都不做——跟沒有學習系統時完全一樣。
"""

from __future__ import annotations

import contextvars
import logging
import math
import re
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Iterator, Optional, Sequence

import numpy as np

from . import model as _model
from .model import EMPTY_MODELS, ActiveModel, ModelSet
from .slots import SLOTS, _number, vectorize

log = logging.getLogger(__name__)
_isfinite = math.isfinite


@dataclass(frozen=True)
class Decision:
    slot: str
    unit: str
    group: str  # 輸入分組
    choice: int  # 最後採用的候選編號
    by: str  # "rule"、"model"；被使用者修正蓋過後在追蹤裡記 "user"
    rule_choice: int
    rule_conf: float
    model_id: Optional[str]  # 這個分組有生效的模型時才有
    model_choice: Optional[int]
    model_conf: Optional[float]  # 校正後的把握度，0–1
    ood: bool  # 特徵超出模型看過的範圍
    rows: list  # 每個候選一列特徵（只放基本特徵，不放指示欄）；binary 只有一列
    candidates: list  # 候選字串；binary 固定 ["false", "true"]
    error: Optional[str] = None  # 推論出錯時 "model_error:<代碼>"，此時 by="rule"


def _as_list(v: Any) -> list:
    """rows／candidates 是清單或元組時照抄一份；其他（None、dict…）→ 空清單。"""
    return list(v) if isinstance(v, (list, tuple)) else []


def _rule(slot: str, unit: str, group: str, rows: Any, candidates: Any, rule_choice: int, rule_conf: float,
          am: Optional[ActiveModel] = None, error: Optional[str] = None, model_choice: Optional[int] = None,
          model_conf: Optional[float] = None, ood: bool = False) -> Decision:
    return Decision(slot=slot, unit=unit, group=group, choice=rule_choice, by="rule", rule_choice=rule_choice, rule_conf=rule_conf,
                    model_id=am.id if am is not None else None, model_choice=model_choice, model_conf=model_conf, ood=ood,
                    rows=_as_list(rows), candidates=_as_list(candidates), error=error)


def _fallback(slot: str, unit: str, group: str, rows: Any, candidates: Any, rule_choice: int, rule_conf: float, e: BaseException) -> Decision:
    """最外層的保險：連組出判斷都出錯時回規則的答案。特徵列與候選照樣留著（追蹤才有用，審查 F10）。"""
    try:
        rows_, cands = _as_list(rows), _as_list(candidates)
    except Exception:  # noqa: BLE001
        rows_, cands = [], []
    return Decision(slot=slot, unit=unit, group=group, choice=rule_choice, by="rule", rule_choice=rule_choice, rule_conf=rule_conf,
                    model_id=None, model_choice=None, model_conf=None, ood=False, rows=rows_, candidates=cands,
                    error=f"model_error:{type(e).__name__}")


def evaluate(model: Optional[ActiveModel], slot: str, unit: str, group: str, rows: Sequence[dict], candidates: Sequence[str],
             rule_choice: int, rule_conf: float) -> Decision:
    """純函式：規格 2.2 的五條規則（範圍保護、tau、例外接住）。不會丟例外。
    影子、考卷、離線重放一律用它，保證跟上線行為相同。"""
    try:
        if model is None:
            return _rule(slot, unit, group, rows, candidates, rule_choice, rule_conf)
        try:
            sl = SLOTS[slot]
            if model.slot != slot:
                raise _model.InferenceError("slot")
            if sl.kind == "binary":
                if len(rows) != 1 or list(candidates) != list(sl.labels or ()):
                    raise _model.InferenceError("shape")
            elif len(rows) != len(candidates) or not rows:
                raise _model.InferenceError("shape")
            compiled = model.compiled if model.compiled is not None else _model._compile(model.pack)
            X = np.asarray([vectorize(slot, r) for r in rows], dtype=np.float64)
            if X.ndim != 2 or X.shape[1] != compiled.lo.shape[0]:
                raise _model.InferenceError("shape")
            ood = _model.out_of_range(compiled, X)
            mchoice, mconf, _ = _model.infer(compiled, X)
            tau = float(model.tau)  # 手造的模型（繞過載入檢查）tau 可能不是數：在這裡接住，特徵照樣留著
            if not math.isfinite(tau):
                raise _model.InferenceError("tau")
        except _model.InferenceError as e:
            return _rule(slot, unit, group, rows, candidates, rule_choice, rule_conf, model, error=f"model_error:{e.code}")
        except Exception as e:  # noqa: BLE001 —— 任何意外都回到規則，不丟進階段
            return _rule(slot, unit, group, rows, candidates, rule_choice, rule_conf, model, error=f"model_error:{type(e).__name__}")
        use = (not ood) and mconf >= tau
        if not use:
            return _rule(slot, unit, group, rows, candidates, rule_choice, rule_conf, model, model_choice=mchoice, model_conf=mconf, ood=ood)
        return Decision(slot=slot, unit=unit, group=group, choice=mchoice, by="model", rule_choice=rule_choice, rule_conf=rule_conf,
                        model_id=model.id, model_choice=mchoice, model_conf=mconf, ood=False, rows=list(rows), candidates=list(candidates))
    except Exception as e:  # noqa: BLE001 —— 連組出規則的答案都出錯（例如參數形狀不對）：照樣回規則
        return _fallback(slot, unit, group, rows, candidates, rule_choice, rule_conf, e)


# ---------------------------------------------------------------- 收集器


_PAGE = re.compile(r"^p(\d+)")


def page_of(unit: str) -> Optional[int]:
    """單位 id 開頭的 pNNN → 頁碼（從 0 起算）；沒有就 None。"""
    m = _PAGE.match(unit or "")
    return int(m.group(1)) - 1 if m else None


def _num(v: Any) -> Optional[float]:
    if v is None or isinstance(v, str):
        return None
    try:
        x = float(v)
    except (TypeError, ValueError, OverflowError):
        return None
    return x if math.isfinite(x) else None


class Collector:
    """一次階段計算的追蹤：被 commit 的判斷、使用者蓋過的單位、量測備註。只在記憶體裡加一筆，寫檔在階段結束後一次完成。"""

    def __init__(self, models: Optional[ModelSet] = None, groups: Optional[dict[int, str]] = None) -> None:
        self.models: ModelSet = models if models is not None else EMPTY_MODELS
        self.groups: dict[int, str] = dict(groups or {})
        self._decisions: dict[tuple[str, str], Decision] = {}
        self._overrides: dict[tuple[str, str], str] = {}
        self._superseded: dict[tuple[str, str], str] = {}  # 產物裡的值後來被別的修正換掉（見 supersede()）
        self._notes: dict[tuple[str, str], dict[str, float]] = {}
        self._warned: set[tuple[str, str, str]] = set()

    def model_for(self, slot: str, group: str) -> Optional[ActiveModel]:
        return self.models.get(slot, group) if self.models else None

    def warn(self, d: Decision) -> None:
        key = (d.slot, d.group, d.error or "")
        if d.error and key not in self._warned:
            self._warned.add(key)
            log.warning("判斷點 %s（%s）的模型出錯（%s），這次改用規則。", d.slot, d.group, d.error)

    def rows(self) -> list[dict]:
        """追蹤的本體列：decision 依（判斷點, 單位）排序，接著 note 依（種類, 單位）排序。
        每個 dict 的鍵都依字母順序放（追蹤寫檔時不再逐一排序，見 trace.write）。"""
        out: list[dict] = []
        for (slot, unit), d in sorted(self._decisions.items()):
            final, by, user = d.choice, d.by, None
            if (slot, unit) in self._superseded and (slot, unit) not in self._overrides:
                shown = self._superseded[(slot, unit)]
                if not (0 <= d.choice < len(d.candidates) and str(d.candidates[d.choice]) == shown):
                    continue  # 這個判斷的值已經不在產物裡（例如改文字後整段只剩第一段字的樣式）：不進追蹤
            if (slot, unit) in self._overrides:
                v = self._overrides[(slot, unit)]
                idx = d.candidates.index(v) if v in d.candidates else -1
                final, by, user = idx, "user", (v if idx >= 0 else None)  # 不在候選裡：不記使用者打的字
            sl = SLOTS.get(slot)
            names = _sorted_features(slot) if sl else None
            # 特徵值幾乎都是有限的浮點數：先直接判斷，不是的才交給 _number()（一頁上千列，省下一點函式呼叫）
            feature_rows = [({k: (v if (type(v := r.get(k)) is float and _isfinite(v)) else _number(v)) for k in names}
                             if names is not None else {str(k): _num(v) for k, v in sorted(r.items())})
                            for r in d.rows if isinstance(r, dict)]
            out.append({
                "by": by, "candidates": [str(c) for c in d.candidates], "error": d.error, "final": int(final), "group": d.group,
                "model": None if d.model_id is None else {"choice": d.model_choice, "conf": _num(d.model_conf), "id": d.model_id},
                "ood": bool(d.ood), "page": page_of(unit), "rows": feature_rows, "rule": {"choice": int(d.rule_choice), "conf": _num(d.rule_conf)},
                "schema": sl.schema if sl else None, "slot": slot, "type": "decision", "unit": unit, "user": user,
            })
        for (kind, unit), values in sorted(self._notes.items()):
            out.append({"kind": kind, "page": page_of(unit), "type": "note", "unit": unit, "values": dict(sorted(values.items()))})
        return out


_SORTED_FEATURES: dict[str, tuple[str, ...]] = {}


def _sorted_features(slot: str) -> tuple[str, ...]:
    """這個判斷點的基本特徵名稱（不含指示欄），依字母排序；追蹤只放這些欄（不放特徵表以外的任何東西）。"""
    names = _SORTED_FEATURES.get(slot)
    if names is None or len(names) != len(SLOTS[slot].features):
        names = _SORTED_FEATURES[slot] = tuple(sorted(f.name for f in SLOTS[slot].features))
    return names


_CURRENT: contextvars.ContextVar[Optional[Collector]] = contextvars.ContextVar("mortise_decide_collector", default=None)


def current() -> Optional[Collector]:
    return _CURRENT.get()


@contextmanager
def collecting(models: Optional[ModelSet] = None, groups: Optional[dict[int, str]] = None) -> Iterator[Collector]:
    """在這個區塊裡，choose() 用 models 判斷，commit()／override()／note() 記進回傳的收集器。
    注意：區塊裡另開的執行緒看不到收集器（contextvars 不會帶進新執行緒）；⑤⑦在呼叫 choose()／note() 的地方沒有另開執行緒。"""
    col = Collector(models, groups)
    token = _CURRENT.set(col)
    try:
        yield col
    finally:
        _CURRENT.reset(token)


def choose(slot: str, unit: str, group: str, rows: Sequence[dict], candidates: Sequence[str], rule_choice: int, rule_conf: float) -> Decision:
    """= evaluate(目前收集器裡「這個判斷點 × 這個分組」的模型, ...)；沒有收集器時一律回規則的答案。不會丟例外。"""
    try:
        col = _CURRENT.get()
        am = col.model_for(slot, group) if col is not None else None
        d = evaluate(am, slot, unit, group, rows, candidates, rule_choice, rule_conf)
        if col is not None and d.error:
            col.warn(d)
        return d
    except Exception as e:  # noqa: BLE001
        return _fallback(slot, unit, group, rows, candidates, rule_choice, rule_conf, e)


def commit(d: Decision) -> None:
    """這個判斷真的寫進產物的那一刻才呼叫；只有 commit 過的會進追蹤。同一個（判斷點, 單位）以最後一次為準。"""
    col = _CURRENT.get()
    if col is not None and d is not None:
        col._decisions[(d.slot, d.unit)] = d


def override(slot: str, unit: str, value: str) -> None:
    """使用者的修正蓋過這個單位：追蹤列改成 by="user"、final＝修正值在候選裡的編號（不在候選裡 → -1，且不記使用者打的字）。
    規則與模型原本的答案照樣留著。這個單位沒有被 commit 過（例如從檔案直接讀出來的字）→ 不產生列。"""
    col = _CURRENT.get()
    if col is not None:
        col._overrides[(slot, unit)] = str(value)


def supersede(slot: str, unit: str, value: str) -> None:
    """這個單位在產物裡最後呈現的值變成 value，但不是使用者對這個判斷點的修正
    （例如⑤的改文字修正：整段換成一段字，整段都用第一段字的樣式，其他段字的判斷結果就不在產物裡了）。
    寫追蹤時：這個單位被使用者蓋過 → 照 override() 記；否則它的答案不等於 value → 這一列不寫（只 commit 真的寫進產物的值）。"""
    col = _CURRENT.get()
    if col is not None:
        col._superseded[(slot, unit)] = str(value)


def note(kind: str, unit: str, values: dict[str, Any]) -> None:
    """不是判斷、但學習用得到的量測（例如⑦每頁每格式分數）。同一個（種類, 單位）以最後一次為準；非有限值丟掉。"""
    col = _CURRENT.get()
    if col is None:
        return
    clean = {str(k): x for k, v in (values or {}).items() if (x := _num(v)) is not None}
    col._notes[(str(kind), str(unit))] = clean
