"""換行框的「斷行安全寬度」：⑤（照原圖斷行加寬框）與 PowerPoint 輸出器（縮窄框）共用。

一段字在某個寬度貪婪斷行（規則同 ai_pdf._break_lines，各輸出器共用），寬度在某個範圍 [lo, hi) 裡斷行位置都一樣：
lo 是最長一行的寬（行尾空白不算，首行加縮排），hi 是「下一個字被拉上來」的寬度。
框寬放在這個範圍的中間，目標軟體的字寬和這裡量的差一點點，斷行也不會變；lo、hi 都跟著字級等比例，所以與頁面大小無關。
字寬用成品的字型量（mortise.tools.fontfind 找到的字型檔；找不到就用驗證字型），量不到時各函式回傳 None。"""

from __future__ import annotations

from typing import Optional, Sequence

from ..artifacts import StyledRun

EPS_PT = 0.05  # 與 ai_pdf 的 wrap_epsilon_pt 相同：斷行寬度的浮點容許誤差
_EM_CACHE: dict[tuple, Optional[float]] = {}

Para = tuple[Sequence[StyledRun], float, list[int]]  # （字、首行縮排 pt、每行第一個字的序號）


def _em(ch: str, family: str, bold: bool) -> Optional[float]:
    key = (ch, family, bold)
    if key not in _EM_CACHE:
        from .docx_common import text_width_pt

        _EM_CACHE[key] = text_width_pt(ch, family, 1.0, bold)
    return _EM_CACHE[key]


def char_widths(runs: Sequence[StyledRun]) -> Optional[list[tuple[str, float]]]:
    """一段的每個字與它的前進寬度（pt），用成品的字型（找不到就用驗證字型）量。量不到字型回傳 None。"""
    chars: list[tuple[str, float]] = []
    for rn in runs:
        size = float(rn.size_pt.value)
        for ch in rn.text:
            em = _em(ch, rn.font.family.value, rn.bold)
            if em is None:
                em = _em(ch, rn.font.verification_family, rn.bold)
            if em is None:
                return None
            chars.append((ch, em * size))
    return chars


def wrap_starts(runs: Sequence[StyledRun], width: float, indent: float) -> Optional[list[int]]:
    """把一段在 width（pt）裡貪婪斷行，回傳每行第一個字的序號。量不到字型回傳 None。"""
    from .ai_pdf import _break_lines

    chars = char_widths(runs)
    if chars is None:
        return None
    return [a for a, _ in _break_lines(chars, width - indent, width, True)]


def longest_line(runs: Sequence[StyledRun], starts: list[int], indent: float) -> Optional[float]:
    """照 starts 斷行時最長一行的寬（pt；行尾空白不算，首行加縮排）。"""
    chars = char_widths(runs)
    if chars is None or not starts or starts[-1] > len(chars):
        return None
    out = 0.0
    for n, a in enumerate(starts):
        b = starts[n + 1] if n + 1 < len(starts) else len(chars)
        seg = chars[a:b]
        while seg and seg[-1][0].isspace():
            seg = seg[:-1]
        out = max(out, sum(w for _, w in seg) + (indent if n == 0 else 0.0))
    return out


def _same(paras: Sequence[Para], width: float) -> bool:
    return all(wrap_starts(runs, width, indent) == starts for runs, indent, starts in paras)


def window(paras: Sequence[Para], span: float) -> Optional[tuple[float, float]]:
    """各段照自己的 starts 斷行時，框寬可以放在哪個範圍 [lo, hi)（pt）：lo＝最長一行，hi＝第一個讓斷行改變的寬度
    （用二分法找，最多找到 lo + span；到 span 都不變就回傳 lo + span）。在 lo 斷行就和 starts 不同（原本的斷行
    不是貪婪斷行排得出來的，例如下一個字明明放得下卻換了行）時回傳 None。"""
    lo = 0.0
    for runs, indent, starts in paras:
        got = longest_line(runs, starts, indent)
        if got is None:
            return None
        lo = max(lo, got)
    if not _same(paras, lo + EPS_PT):
        return None
    a, b = lo + EPS_PT, lo + span
    if _same(paras, b):
        return lo, b
    while b - a > 0.01:
        m = (a + b) / 2
        if _same(paras, m):
            a = m
        else:
            b = m
    return lo, b
