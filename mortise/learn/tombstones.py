"""墓碑（規格 2.4、3.5）：刪除工作或撤回「拿去學」時，立刻寫下的一筆紀錄。

為什麼要有：觀察員在背景慢慢抄帳本；一個較早的「跑完」事件可能在刪除之後才被處理，伺服器重啟時佇列裡的事件也會不見。
只靠「刪除時把列刪掉」擋不住這些情況，所以刪除先寫墓碑；**任何程式寫帳本、建教材、送稽核題之前都先查墓碑**，
刪掉的就不會被抄回來（墓碑在磁碟上，重啟之後照樣有效）。

- 檔案：<學習資料夾>/tombstones.jsonl，每列 {"v":1,"t","op":"add"|"lift","job":<加鹽 16 碼>,"doc":<加鹽 16 碼>|null,"reason"}。
- 只存 sha256(鹽 + 工作 id) 與 sha256(鹽 + doc_id) 的前 16 碼，不存工作 id 本身（不然「刪除後查不到 id」做不到）。
- 補開同意時寫一列 "lift"（解除）蓋過先前的墓碑：一份工作「死了沒」看它最後一列。
- 寫入都在 ledger 鎖內；讀不拿鎖（只增不改的檔，逐列讀；依檔案大小增量快取，所以每寫一列帳本都查一次也很便宜）。

每個寫入點要用的檢查：check(job_id, job_dir) —— 沒有墓碑、（給了工作資料夾時）job.json 還在、而且仍然「拿去學」。
"""

from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

from . import locks, paths
from .schema import TombstoneRow

REASONS = ("delete", "withdraw")


class _State:
    __slots__ = ("ino", "offset", "last", "docs")

    def __init__(self) -> None:
        self.ino = -1
        self.offset = 0
        self.last: dict[str, tuple[str, Optional[str]]] = {}  # 加鹽工作 → (最後的 op, 加鹽 doc)
        self.docs: dict[str, Optional[str]] = {}


_CACHE: dict[str, _State] = {}
_CACHE_LOCK = threading.Lock()


def _refresh(root: paths.Root) -> _State:
    """依檔案的 inode 與大小增量讀新的列；檔案被改寫（purge）或換掉就從頭讀。"""
    f = paths.tombstones_file(root)
    key = str(f.absolute())
    with _CACHE_LOCK:
        st = _CACHE.get(key)
        if st is None:
            st = _CACHE[key] = _State()
        try:
            s = os.stat(f)
        except FileNotFoundError:
            st.ino, st.offset, st.last = -1, 0, {}
            return st
        if s.st_ino != st.ino or s.st_size < st.offset:
            st.ino, st.offset, st.last = s.st_ino, 0, {}
        if s.st_size == st.offset:
            return st
        with open(f, "rb") as fh:
            fh.seek(st.offset)
            chunk = fh.read(s.st_size - st.offset)
        end = chunk.rfind(b"\n")
        if end < 0:  # 只有半列（別人正在寫）：下次再讀
            return st
        for line in chunk[: end + 1].splitlines():
            try:
                row = json.loads(line)
                op, job = row["op"], row["job"]
            except (ValueError, KeyError, TypeError):
                continue
            if op in ("add", "lift") and isinstance(job, str):
                st.last[job] = (op, row.get("doc"))
        st.offset += end + 1
        return st


def _append(row: dict, root: paths.Root) -> None:
    """在 ledger 鎖內附加一列（呼叫端要拿著鎖）。"""
    f = paths.tombstones_file(root)
    f.parent.mkdir(parents=True, exist_ok=True)
    data = (json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
    fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        _ensure_newline(fd)
        os.write(fd, data)
        os.fsync(fd)
    finally:
        os.close(fd)


def _ensure_newline(fd: int) -> None:
    """上一個寫入者如果死在半列，先補一個換行，免得新的列黏在半列後面一起壞掉。"""
    size = os.fstat(fd).st_size
    if size == 0:
        return
    last = os.pread(fd, 1, size - 1) if hasattr(os, "pread") else b"\n"
    if last != b"\n":
        os.write(fd, b"\n")


def add(job_id: str, doc_id: Optional[str], reason: str, root: paths.Root = None) -> None:
    """寫墓碑（在 ledger 鎖內，一直等到拿到鎖）。reason ∈ "delete"、"withdraw"。寫完才回來（fsync）。"""
    if reason not in REASONS:
        raise ValueError(f"墓碑的原因只能是 {REASONS}")
    row = TombstoneRow(t=paths.iso(), op="add", job=paths.salted(job_id, root),
                       doc=paths.salted(doc_id, root) if doc_id else None, reason=reason).model_dump(mode="json")
    with locks.hold("ledger", None, root):
        _append(row, root)


def lift(job_id: str, doc_id: Optional[str], root: paths.Root = None) -> None:
    """補開同意時解除墓碑（寫一列 "lift"）。"""
    row = TombstoneRow(t=paths.iso(), op="lift", job=paths.salted(job_id, root),
                       doc=paths.salted(doc_id, root) if doc_id else None, reason="consent").model_dump(mode="json")
    with locks.hold("ledger", None, root):
        _append(row, root)


def is_dead(job_id: str, root: paths.Root = None) -> bool:
    """這份工作最後一列墓碑是 "add"（刪除或撤回之後沒有再補開）。"""
    h = paths.salted(job_id, root)
    st = _refresh(root)
    return st.last.get(h, ("lift", None))[0] == "add"


def is_dead_hash(job_hash: str, root: paths.Root = None) -> bool:
    """同 is_dead，但直接給加鹽後的工作雜湊（群組索引、事件裡只有雜湊）。"""
    st = _refresh(root)
    return st.last.get(job_hash, ("lift", None))[0] == "add"


def dead_jobs(root: paths.Root = None) -> set[str]:
    """仍有效的墓碑（加鹽的工作雜湊）。"""
    st = _refresh(root)
    return {j for j, (op, _d) in st.last.items() if op == "add"}


def dead_docs(root: paths.Root = None) -> set[str]:
    """仍有效的墓碑所對應的文件（加鹽的 doc 值）。資料站建教材時，用它擋掉「同一份檔案」在別處留下的列。"""
    st = _refresh(root)
    return {d for op, d in st.last.values() if op == "add" and d}


def _consent_learn(job_dir: Path) -> Optional[bool]:
    """job.json 的 consent.learn；job.json 不在 → None。"""
    try:
        data = json.loads((Path(job_dir) / "job.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return False  # 讀不懂就當作沒同意（寧可少抄）
    consent = data.get("consent") if isinstance(data, dict) else None
    return bool(isinstance(consent, dict) and consent.get("learn") is True)


def check(job_id: str, job_dir: Optional[Path] = None, root: paths.Root = None) -> Optional[str]:
    """每個寫入點在寫任何一列之前呼叫（規格 2.4「每個寫入者都要先查墓碑」）。
    回傳 None 表示可以寫；否則是原因代碼：
      "tombstone"  這份工作有有效的墓碑（被刪除或撤回了）
      "missing"    給了工作資料夾，但 job.json 已經不在（補抄時：工作被刪掉了）
      "no_consent" job.json 的 consent.learn 不是 true（沒同意，或撤回了）
    沒給 job_dir 時只查墓碑（例如稽核題收回後、建教材時，工作資料夾可能早就過期）。"""
    if is_dead(job_id, root):
        return "tombstone"
    if job_dir is not None:
        learn = _consent_learn(job_dir)
        if learn is None:
            return "missing"
        if not learn:
            return "no_consent"
    return None


def may_write(job_id: str, job_dir: Optional[Path] = None, root: paths.Root = None) -> bool:
    """check(...) is None。"""
    return check(job_id, job_dir, root) is None


def purge(keep_days: int, root: paths.Root = None, *, now: Optional[datetime] = None) -> int:
    """刪掉超過保存期限的墓碑列（規格 6.3：跟帳本一樣 365 天）。在 ledger 鎖內改寫（暫存檔改名）。回傳刪了幾列。
    一份工作只要還有期限內的列就整份保留（不會只剩一列「解除」而讓舊的「刪除」消失後狀態翻轉）。"""
    f = paths.tombstones_file(root)
    cutoff = (now or paths.utcnow()) - timedelta(days=keep_days)
    with locks.hold("ledger", None, root):
        try:
            lines = f.read_bytes().splitlines()
        except FileNotFoundError:
            return 0
        rows: list[tuple[bytes, Optional[dict]]] = []
        recent: set[str] = set()
        for ln in lines:
            try:
                row = json.loads(ln)
                t = paths.parse_iso(row["t"])
            except (ValueError, KeyError, TypeError):
                rows.append((ln, None))
                continue
            rows.append((ln, row))
            if t >= cutoff:
                recent.add(str(row.get("job")))
        kept = [ln for ln, row in rows if row is not None and str(row.get("job")) in recent]
        removed = len(lines) - len(kept)
        if removed:
            paths.atomic_write(f, b"".join(ln + b"\n" for ln in kept))
        return removed
