"""判斷點登記表：每個判斷點的名字、所屬階段、種類、特徵表（規格 2.2）。

判斷點是流水線裡「候選已經由演算法量好、只差選哪一個」的地方。規則永遠先算好答案；
有換上的模型、而且模型有把握時，才由模型選（見 runtime.py）。

這個套件只相依 numpy 與標準函式庫，不 import mortise.config、mortise.learn（引擎不可以 import 學習系統）。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Mapping, Optional


@dataclass(frozen=True)
class Feature:
    """特徵表的一欄。"""

    name: str  # 例如 "stroke_ratio"
    missing: float = 0.0  # 缺值時填的數（明確寫出，不用 NaN）
    indicator: bool = False  # True 時多一欄 "<name>__missing"（0／1），緊接在原欄位後面


@dataclass(frozen=True)
class Slot:
    """一個判斷點。"""

    name: str  # "s5.bold"
    stage: int  # 5；0 表示流水線之外（品質裁判）
    kind: str  # "binary"（是／否）或 "choose"（在候選中選一個）
    schema: str  # 特徵表版本，"1" 起算；特徵的名稱、順序、算法任何一項改了就加一
    features: tuple[Feature, ...]
    labels: Optional[tuple[str, ...]] = None  # binary 固定 ("false", "true")；choose 為 None（候選每次不同）


KINDS = ("binary", "choose")
BINARY_LABELS = ("false", "true")

# 輸入類型（①對每一頁的判定，InputType 的值）→ 輸入分組。字是從 PDF 直接讀出來的（Provenance.EXACT）不經過判斷點，
# 所以原生 PDF 與混合 PDF 的頁裡會經過判斷點的，只有「要靠辨識」的字，歸在 scanned_pdf（白話「PDF 裡要辨識的頁」）。
GROUP_OF_INPUT: dict[str, str] = {
    "screenshot": "screenshot", "photo": "photo",
    "scanned_pdf": "scanned_pdf", "native_pdf": "scanned_pdf", "mixed_pdf": "scanned_pdf",
}
GROUPS: tuple[str, ...] = ("screenshot", "photo", "scanned_pdf")
UNKNOWN_GROUP = "unknown"

SLOTS: dict[str, Slot] = {}


def group_of(input_type: Any) -> str:
    """InputType 的值（字串或列舉）→ 輸入分組；不認得的回 "unknown"（不會有任何模型對到它，等於只用規則）。"""
    v = getattr(input_type, "value", input_type)
    return GROUP_OF_INPUT.get(str(v), UNKNOWN_GROUP)


def register(slot: Slot) -> None:
    """登記一個判斷點。流水線外的判斷點（例如 judge.page，stage 0）由學習系統在執行時登記。
    同名而且內容相同：什麼都不做；同名但內容不同：ValueError（防止兩份程式對同一個判斷點的特徵表說法不一）。"""
    if slot.kind not in KINDS:
        raise ValueError(f"判斷點 {slot.name} 的種類只能是 binary 或 choose，收到 {slot.kind!r}")
    if slot.kind == "binary" and tuple(slot.labels or ()) != BINARY_LABELS:
        raise ValueError(f"是／否型判斷點 {slot.name} 的選項必須是 {BINARY_LABELS}")
    names = [f.name for f in slot.features]
    if len(set(names)) != len(names):
        raise ValueError(f"判斷點 {slot.name} 的特徵名稱重複")
    old = SLOTS.get(slot.name)
    if old is not None and old != slot:
        raise ValueError(f"判斷點 {slot.name} 已經登記過，而且內容不同")
    SLOTS[slot.name] = slot


def get(slot: str) -> Slot:
    try:
        return SLOTS[slot]
    except KeyError:
        raise KeyError(f"沒有登記這個判斷點：{slot}") from None


def columns(slot: str) -> tuple[str, ...]:
    """模型看到的欄位名稱與順序（含指示欄）。model.json 的 "features" 必須與它完全相同。"""
    out: list[str] = []
    for f in get(slot).features:
        out.append(f.name)
        if f.indicator:
            out.append(f"{f.name}__missing")
    return tuple(out)


def _number(v: Any) -> Optional[float]:
    """可以當特徵的數：布林轉 0／1；None、字串、非有限值（含大到轉不成浮點數的整數）一律當缺值。"""
    if type(v) is float:  # 最常見的情形先判斷（追蹤每頁上千個數）
        return v if math.isfinite(v) else None
    if v is None or isinstance(v, str):
        return None
    try:
        x = float(v)
    except (TypeError, ValueError, OverflowError):
        return None
    return x if math.isfinite(x) else None


def vectorize(slot: str, row: Mapping[str, Any]) -> list[float]:
    """一列特徵 → 數值向量（順序同 columns()）。None、缺鍵、非有限值 → Feature.missing，有指示欄時指示欄填 1。"""
    out: list[float] = []
    for f in get(slot).features:
        x = _number(row.get(f.name)) if row is not None else None
        out.append(float(f.missing) if x is None else x)
        if f.indicator:
            out.append(1.0 if x is None else 0.0)
    return out


def clean_row(slot: str, row: Mapping[str, Any]) -> dict[str, Optional[float]]:
    """寫進追蹤的那一列：只放特徵表裡的基本特徵（不放指示欄），值是有限的浮點數或 None。"""
    return {f.name: _number(row.get(f.name)) for f in get(slot).features}


def _builtin() -> None:
    """內建的兩個判斷點（第一期）。宣告放在各自的檔案（s5_bold.py、s5_font.py）。"""
    from .s5_bold import SLOT as bold
    from .s5_font import SLOT as font

    for s in (bold, font):
        register(s)


_builtin()
