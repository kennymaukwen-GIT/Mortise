"""判斷點 s5.font：這段字用哪個字型（規格 4.1）。

單位與位置同 s5.bold（_settle() 的字型定案）。候選固定順序：這段字自己的前 5 名、段落投票的贏家、整份文件的字型，
去掉重複（保留第一次出現）；規則的答案如果不在其中就附加在最後，保證規則的答案是合法的候選編號。
候選字串一律是本機字型庫的正規化名稱（FontCandidate.name），不是檔案裡的原始名稱（raw_name，文件作者可以任意填）。
"""

from __future__ import annotations

from typing import Mapping, Optional, Sequence

from .slots import Feature, Slot

SLOT = Slot(
    name="s5.font", stage=5, kind="choose", schema="1",
    features=(
        Feature("own_score"),  # 在這段字自己候選表裡的分數；不在表裡 0
        Feature("own_rank"),  # 名次（1 起算）；不在表裡 9
        Feature("is_own_top"),  # 是不是這段字自己的第一名
        Feature("para_share"),  # 段落投票的得票比例
        Feature("is_para_winner"),  # 是不是段落投票的贏家
        Feature("winner_strength"),  # 支持贏家的段裡最高的分數
        Feature("is_doc_font"),  # 是不是整份文件（同一書寫系統）的字型
        Feature("top_gap"),  # 這段字自己第一名與第二名的分數差
        Feature("chars"),  # 這段字的字數
        Feature("size_conf"),  # 字級的信心值
        Feature("cjk"),  # 是不是中日韓文字
        Feature("paper"),  # 這頁是不是紙張影像
        Feature("para_runs"),  # 段落（或同一組表格格子）裡有幾段字
        Feature("rule_pick"),  # 規則是不是選這個
    ),
    labels=None,
)

OWN_TOP = 5
NOT_RANKED = 9


def candidates(own: Sequence[str], winner: Optional[str], doc_font: Optional[str], rule_family: Optional[str]) -> list[str]:
    """候選清單（固定順序、去重）。"""
    out: list[str] = []
    for name in [*own[:OWN_TOP], winner, doc_font]:
        if name and name not in out:
            out.append(name)
    if rule_family and rule_family not in out:
        out.append(rule_family)
    return out


def rows(cands: Sequence[str], *, own: Sequence[tuple[str, float]], votes: Mapping[str, float], winner: Optional[str],
         winner_strength: float, doc_font: Optional[str], chars: int, size_conf: float, cjk: bool, paper: bool,
         para_runs: int, rule_family: Optional[str]) -> list[dict[str, Optional[float]]]:
    """每個候選一列特徵。own 是這段字自己的候選（名稱, 分數），依名次排好；votes 是同一書寫系統的段落投票（名稱 → 票數）。"""
    total = sum(votes.values())
    score_of: dict[str, float] = {}
    rank_of: dict[str, int] = {}
    for k, (name, score) in enumerate(own):
        if name not in rank_of:
            rank_of[name] = k + 1
            score_of[name] = float(score)
    top = own[0][0] if own else None
    gap = float(own[0][1]) - float(own[1][1]) if len(own) >= 2 else 0.0
    out = []
    for name in cands:
        out.append({
            "own_score": score_of.get(name, 0.0),
            "own_rank": float(rank_of.get(name, NOT_RANKED)),
            "is_own_top": 1.0 if name == top else 0.0,
            "para_share": float(votes.get(name, 0.0)) / total if total > 0 else 0.0,
            "is_para_winner": 1.0 if name == winner else 0.0,
            "winner_strength": float(winner_strength),
            "is_doc_font": 1.0 if name == doc_font else 0.0,
            "top_gap": gap,
            "chars": float(chars),
            "size_conf": float(size_conf),
            "cjk": 1.0 if cjk else 0.0,
            "paper": 1.0 if paper else 0.0,
            "para_runs": float(para_runs),
            "rule_pick": 1.0 if name == rule_family else 0.0,
        })
    return out
