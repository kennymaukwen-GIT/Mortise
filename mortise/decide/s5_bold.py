"""判斷點 s5.bold：這段字是不是粗體（規格 4.1）。

單位：③某一行的第幾段字，寫成 "<③ TextLine 的 id>#<這段字在 TextLine.runs 裡的索引>"。
位置：mortise/stages/s5_settings.py 的 _settle()。字是從檔案直接讀出來的（Provenance.EXACT，原生 PDF）不經過這裡。

特徵表（版本 1）全部是 _settle() 裡本來就算好的量，不為了特徵多做影像運算，
而且**不用任何絕對字級**：同一張截圖推成 A4 或 A3，每一列特徵都相同（只用比例、影像上的像素、③自己的判斷）。
"""

from __future__ import annotations

import math
from typing import Optional

from .slots import BINARY_LABELS, Feature, Slot

SLOT = Slot(
    name="s5.bold", stage=5, kind="binary", schema="1",
    features=(
        Feature("stroke_ratio", -1.0, True),  # ③量到的筆畫粗細比（TextRun.stroke_ratio）
        Feature("size_rel_page"),  # 這段字的字級 ÷ 同一頁所有量測字段字級的中位數（以字數加權）
        Feature("size_rel_para"),  # 這段字的字級 ÷ 同一段落（或同一組表格格子）字級的中位數
        Feature("size_px", -1.0, True),  # 工作影像上的字高像素（③的相對字級 × 工作影像寬）
        Feature("stroke_px", -1.0, False),  # 筆畫粗細比 × 字高像素
        Feature("s3_bold"),  # ③的粗體判斷（1／0）
        Feature("s3_bold_conf"),  # ③的粗體判斷信心
        Feature("para_vote"),  # 段落的粗體票數 ÷ 總票數，介於 -1 與 1
        Feature("group_ratio", -1.0, True),  # 筆畫粗細比 ÷ 同字級群組的加權中位數（群組太小是缺值）
        Feature("group_chars"),  # 同字級群組的字數，取 log1p
        Feature("rel_bold"),  # _relative_bold() 的答案：1、0；沒意見 -1
        Feature("chars"),  # 這段字的字數
        Feature("cjk"),  # 是不是中日韓文字
        Feature("paper"),  # 這頁是不是紙張影像
        Feature("size_conf"),  # 字級的信心值
        Feature("font_top_score"),  # 字型候選第一名的分數（沒有候選 0）
    ),
    labels=BINARY_LABELS,
)


def _ratio(a: Optional[float], b: Optional[float]) -> Optional[float]:
    if a is None or b is None or not b or not math.isfinite(a) or not math.isfinite(b):
        return None
    return a / b


def row(*, stroke_ratio: Optional[float], size_pt: float, page_median_pt: Optional[float], para_median_pt: Optional[float],
        size_rel: float, page_px_w: Optional[float], s3_bold: bool, s3_bold_conf: float, para_vote: float,
        group: Optional[tuple[float, float]], rel_bold: Optional[bool], chars: int, cjk: bool, paper: bool,
        size_conf: float, font_top_score: Optional[float]) -> dict[str, Optional[float]]:
    """一段字的特徵列。
    size_pt、page_median_pt、para_median_pt 是同一個尺度的字級（都乘上同一個頁寬），只拿來算比例；
    size_rel 是③的相對字級（字高 ÷ 頁寬），乘上工作影像寬就是字高像素；
    group 是 group_stats() 的（加權中位數, 字數）；群組太小或沒有筆畫粗細比時為 None。"""
    sr = float(stroke_ratio) if stroke_ratio else None  # 0 與 None 一樣：③沒量到（規則也這樣看）
    size_px = size_rel * page_px_w if page_px_w else None
    median, n = group if group is not None else (None, None)
    return {
        "stroke_ratio": sr,
        "size_rel_page": _ratio(size_pt, page_median_pt),
        "size_rel_para": _ratio(size_pt, para_median_pt),
        "size_px": size_px,
        "stroke_px": sr * size_px if (sr is not None and size_px is not None) else None,
        "s3_bold": 1.0 if s3_bold else 0.0,
        "s3_bold_conf": float(s3_bold_conf),
        "para_vote": float(para_vote),
        "group_ratio": _ratio(sr, median),
        "group_chars": math.log1p(float(n)) if n else 0.0,
        "rel_bold": -1.0 if rel_bold is None else (1.0 if rel_bold else 0.0),
        "chars": float(chars),
        "cjk": 1.0 if cjk else 0.0,
        "paper": 1.0 if paper else 0.0,
        "size_conf": float(size_conf),
        "font_top_score": float(font_top_score) if font_top_score is not None else 0.0,
    }


def rule_conf(*, source: str, s3_conf: float, para_vote: float, group_ratio: Optional[float], threshold: float) -> float:
    """規則這次有多有把握（只記進追蹤供日後比較，不影響任何決定）：
    "s3"：③自己有把握（信心 ≥ 門檻）時就是③的信心；"para"：跟段落多數時是票數比例的絕對值；
    "relative"：同字級群組的相對粗細蓋過時，離門檻越遠越有把握（0.5 到 1）。"""
    if source == "relative" and group_ratio is not None and threshold > 0:
        return min(1.0, 0.5 + abs(group_ratio / threshold - 1.0))
    if source == "para":
        return min(1.0, abs(float(para_vote)))
    return min(1.0, max(0.0, float(s3_conf)))
