"""健康計數（規格 2.4）：模型對所有工作生效，包括沒同意、從手機上傳的；那些工作上的錯誤也要看得到，但不能記內容。
所以每天每個「判斷點 × 分組 × 模型」只記一列合計，放在 ledger/health-YYYYMM.jsonl：
{date, slot, group, model, jobs, units, units_by_model, ood_units, model_errors, revert_actions, units_changed, lines_changed}。
沒有工作 id、沒有特徵。

- counts_from_trace()：一份工作的追蹤（decision 列）→ 每個 (判斷點, 分組, 模型 id 或 None) 一筆。
- add()：在 ledger 鎖內把幾筆合併進當月檔（讀 → 加 → 暫存檔改名），同一個 (日期, 判斷點, 分組, 模型) 永遠只有一列。
- add_revert()：使用者在檔案上「改回規則」時加 revert_actions（上線站呼叫）。
- 地基另外加的兩欄（上線站自動退回第 2 條要「被模型改過答案的段落數 M」）：
  units_changed = 模型做主、而且選得跟規則不同的單位數；
  lines_changed = 這些單位落在幾個元素上（單位 id 的 # 前面那段，例如同一行字的幾個片段算一個）。
"""

from __future__ import annotations

from datetime import datetime
from typing import Iterable, Optional

from . import ledger, locks, paths
from .schema import HealthRow

COUNT_FIELDS = ("jobs", "units", "units_by_model", "ood_units", "model_errors", "revert_actions", "units_changed", "lines_changed")


def _model_id(row: dict) -> Optional[str]:
    m = row.get("model")
    if isinstance(m, dict) and isinstance(m.get("id"), str) and m.get("id"):
        return m["id"]
    return None


def counts_from_trace(trace_rows: Iterable[dict]) -> list[dict]:
    """一份追蹤的列（只看 type="decision"；沒有 type 的列當成判斷列）→ 每個 (slot, group, model) 一筆計數，jobs=1。
    by="user"（使用者修正蓋過）的單位照樣算進 units；它原本是不是模型做主，追蹤裡已經看不出來，所以不算進 units_by_model。"""
    acc: dict[tuple[str, str, Optional[str]], dict] = {}
    elems: dict[tuple[str, str, Optional[str]], set[str]] = {}
    for r in trace_rows:
        if not isinstance(r, dict) or r.get("type", "decision") != "decision":
            continue
        slot, group = r.get("slot"), r.get("group")
        if not isinstance(slot, str) or not isinstance(group, str):
            continue
        mid = _model_id(r)
        k = (slot, group, mid)
        c = acc.get(k)
        if c is None:
            c = acc[k] = {"slot": slot, "group": group, "model": mid, **{f: 0 for f in COUNT_FIELDS}}
            c["jobs"] = 1
            elems[k] = set()
        c["units"] += 1
        if r.get("ood"):
            c["ood_units"] += 1
        if r.get("error"):
            c["model_errors"] += 1
        if r.get("by") == "model":
            c["units_by_model"] += 1
            m, rule = r.get("model") or {}, r.get("rule") or {}
            if isinstance(m, dict) and isinstance(rule, dict) and m.get("choice") is not None and m.get("choice") != rule.get("choice"):
                c["units_changed"] += 1
                elems[k].add(str(r.get("unit", "")).split("#", 1)[0])
    for k, c in acc.items():
        c["lines_changed"] = len(elems[k])
    return [acc[k] for k in sorted(acc, key=lambda x: (x[0], x[1], x[2] or ""))]


def _today() -> str:
    return paths.utcnow().strftime("%Y-%m-%d")


def _key(r: dict) -> tuple[str, str, str, str]:
    return (str(r.get("date")), str(r.get("slot")), str(r.get("group")), str(r.get("model") or ""))


def add(counts: list[dict], root: paths.Root = None, *, day: Optional[str] = None, wait_s: Optional[float] = 5.0) -> None:
    """把幾筆計數合併進 day（預設今天，UTC，"YYYY-MM-DD"）那個月的檔：在 ledger 鎖內讀 → 加 → 暫存檔改名。
    每個 (date, slot, group, model) 恰好一列。計數驗證不過 → ValueError，什麼都不寫。拿不到鎖 → locks.LockBusy。"""
    d = day or _today()
    datetime.strptime(d, "%Y-%m-%d")  # 格式不對 → ValueError
    adds: list[dict] = []
    for c in counts:
        row = {"v": 1, "date": d, "slot": c.get("slot"), "group": c.get("group"), "model": c.get("model")}
        for f in COUNT_FIELDS:
            row[f] = int(c.get(f, 0) or 0)
        adds.append(HealthRow.model_validate(row).model_dump(mode="json"))
    if not adds:
        return
    path = paths.ledger_file("health", d[:4] + d[5:7], root)
    with locks.hold("ledger", wait_s, root):
        merged: dict[tuple, dict] = {}
        order: list[tuple] = []
        for r in ledger._iter_file(path):
            try:
                clean = HealthRow.model_validate(r).model_dump(mode="json")
            except ValueError:
                continue  # 壞列略過（改寫時一併清掉）
            k = _key(clean)
            if k in merged:  # 舊檔裡同一格出現兩次（不該發生）：合併
                for f in COUNT_FIELDS:
                    merged[k][f] += clean[f]
            else:
                merged[k] = clean
                order.append(k)
        for a in adds:
            k = _key(a)
            if k in merged:
                for f in COUNT_FIELDS:
                    merged[k][f] += a[f]
            else:
                merged[k] = a
                order.append(k)
        data = b"".join(ledger.encode(merged[k]) for k in sorted(order))
        paths.atomic_write(path, data)


def add_revert(slot: str, group: str, model: Optional[str], n: int = 1, root: paths.Root = None, *, day: Optional[str] = None) -> None:
    """使用者在檔案上「改回規則」n 個動作（上線站呼叫）。"""
    add([{"slot": slot, "group": group, "model": model, "jobs": 0, "revert_actions": int(n)}], root, day=day)


def read(months: Optional[Iterable[str]] = None, root: paths.Root = None) -> list[dict]:
    """依月份由舊到新、每月依 (日期, 判斷點, 分組, 模型) 排好的列。months=None 是全部月份。"""
    out = []
    for r in ledger.read("health", months, root):
        try:
            out.append(HealthRow.model_validate(r).model_dump(mode="json"))
        except ValueError:
            continue
    return out


def totals(rows: Iterable[dict], *, slot: Optional[str] = None, group: Optional[str] = None, model: Optional[str] = None,
           since: Optional[str] = None) -> dict[str, int]:
    """把幾列加總（給狀態頁、自動退回、重訓觸發用）。since 是 "YYYY-MM-DD"（含當天）。"""
    tot = {f: 0 for f in COUNT_FIELDS}
    for r in rows:
        if slot is not None and r.get("slot") != slot:
            continue
        if group is not None and r.get("group") != group:
            continue
        if model is not None and r.get("model") != model:
            continue
        if since is not None and str(r.get("date")) < since:
            continue
        for f in COUNT_FIELDS:
            tot[f] += int(r.get(f, 0) or 0)
    return tot
