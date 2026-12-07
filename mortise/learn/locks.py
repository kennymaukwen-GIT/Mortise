"""學習資料夾的四把檔案鎖（規格 2.4）。

一律用 fcntl.flock：程序死掉，作業系統會自動放開鎖；不用「檔案存在」當鎖（程序被殺會留下永遠的鎖）。

| 鎖        | 誰拿                                   | 預設等多久 | 拿不到時                                     |
|-----------|----------------------------------------|------------|----------------------------------------------|
| nightly   | 夜間流程（整趟）                        | 0（只試一次）| 第二趟立刻結束並說明                         |
| ledger    | 帳本、墓碑、群組索引、教材、健康計數的寫入 | 5 秒       | 觀察員重排進佇列；刪除請求自己傳 None 一直等 |
| costs     | 花費帳本的預扣與結算                    | 0.15 秒    | 流水線跳過這次 Claude 呼叫，不卡轉檔          |
| registry  | active.json、revoked.json、history.jsonl | 5 秒       | 等不到就報錯                                 |

- 夜間流程不會拿著帳本鎖跑一小時：它每寫一列才短暫拿一次。
- 同一條執行緒對同一把鎖可以重入（例如 ledger.forget_job 拿著帳本鎖時呼叫 tombstones.add，後者也拿帳本鎖）。
- 不同執行緒、不同程序互斥。costs 鎖與 mortise/ai/budget.py 自己開的 flock 是同一個檔（locks/costs.lock），
  flock 以「開檔」為單位，所以兩邊即使在同一個程序裡也互相排斥。
- costs 的 0.15 秒與 budget.PIPELINE_LOCK_WAIT_S 相同（整合時統一）：規格 2.4 要「200 毫秒內跳過」，
  等 0.2 秒加上開檔與記錄，實測整段 202 毫秒，超過；等 0.15 秒實測 151 毫秒。
"""

from __future__ import annotations

import os
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional

from . import paths

try:
    import fcntl
except ImportError:  # pragma: no cover —— Windows：只剩同一個程序內的互斥
    fcntl = None  # type: ignore[assignment]

DEFAULT_WAIT: dict[str, float] = {"nightly": 0.0, "ledger": 5.0, "costs": 0.15, "registry": 5.0}

_DEFAULT = object()
# 輪詢的間隔（秒）：從 2 毫秒開始加倍到 50 毫秒。flock 沒有「等多久」的參數，只能非阻塞地重試。
_POLL_MIN = 0.002
_POLL_MAX = 0.05


class LockBusy(Exception):
    """在等待時間內拿不到鎖。name 是鎖的名稱（nightly、ledger、costs、registry）。"""

    def __init__(self, name: str, waited_s: float = 0.0) -> None:
        super().__init__(f"學習資料夾的 {name} 鎖被別的程序佔著（等了 {waited_s:.2f} 秒）")
        self.name = name
        self.waited_s = waited_s


class _Held:
    __slots__ = ("fd", "count")

    def __init__(self, fd: int) -> None:
        self.fd = fd
        self.count = 1


_LOCAL = threading.local()
# 同一個程序裡不同執行緒之間的互斥：flock 在 Linux 上以開檔為單位，兩個執行緒各自 open() 本來就互斥；
# 但在某些平台（例如 NFS 退回 fcntl 鎖）同一程序的鎖不互斥，所以另外加一把程序內的鎖保險。
_PROC_LOCKS: dict[str, threading.Lock] = {}
_PROC_GUARD = threading.Lock()


def _held() -> dict[str, _Held]:
    d = getattr(_LOCAL, "held", None)
    if d is None:
        d = _LOCAL.held = {}
    return d


def _proc_lock(key: str) -> threading.Lock:
    with _PROC_GUARD:
        lk = _PROC_LOCKS.get(key)
        if lk is None:
            lk = _PROC_LOCKS[key] = threading.Lock()
        return lk


@contextmanager
def hold(name: str, wait_s: Optional[float] = _DEFAULT, root: paths.Root = None) -> Iterator[None]:  # type: ignore[assignment]
    """拿 locks/<name>.lock。不給 wait_s → DEFAULT_WAIT[name]；None → 一直等；0 → 只試一次；拿不到 → LockBusy。

    用法：
        with locks.hold("ledger"):
            ...  # 一次附加或一次改寫
    """
    if name not in DEFAULT_WAIT:
        raise ValueError(f"沒有這把鎖：{name}")
    if wait_s is _DEFAULT:
        wait_s = DEFAULT_WAIT[name]
    path = paths.lock_file(name, root)
    key = str(path.absolute())
    held = _held()
    h = held.get(key)
    if h is not None:  # 同一條執行緒重入
        h.count += 1
        try:
            yield
        finally:
            h.count -= 1
        return

    start = time.monotonic()
    deadline = None if wait_s is None else start + max(0.0, float(wait_s))
    plock = _proc_lock(key)
    if not _acquire_thread(plock, deadline):
        raise LockBusy(name, time.monotonic() - start)
    fd = -1
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        if fcntl is not None and not _acquire_flock(fd, deadline):
            raise LockBusy(name, time.monotonic() - start)
        held[key] = _Held(fd)
        try:
            yield
        finally:
            held.pop(key, None)
            if fcntl is not None:
                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                except OSError:
                    pass
    finally:
        if fd >= 0:
            os.close(fd)
        plock.release()


def _acquire_thread(lk: threading.Lock, deadline: Optional[float]) -> bool:
    if deadline is None:
        return lk.acquire()
    left = deadline - time.monotonic()
    return lk.acquire(timeout=max(0.0, left)) if left > 0 else lk.acquire(blocking=False)


def _acquire_flock(fd: int, deadline: Optional[float]) -> bool:
    delay = _POLL_MIN
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except (BlockingIOError, PermissionError):
            pass
        except OSError as e:  # EINTR 之類：再試
            if e.errno not in (4, 11, 35):
                raise
        if deadline is not None:
            left = deadline - time.monotonic()
            if left <= 0:
                return False
            time.sleep(min(delay, left))
        else:
            time.sleep(delay)
        delay = min(delay * 2, _POLL_MAX)


def is_held(name: str, root: paths.Root = None) -> bool:
    """這條執行緒現在是不是拿著這把鎖（給「必須在鎖內呼叫」的函式自我檢查用）。"""
    return str(paths.lock_file(name, root).absolute()) in _held()


def try_probe(name: str, root: paths.Root = None) -> bool:
    """這把鎖現在有沒有被別人拿著（只試一次，馬上放開）。True = 空著。給狀態頁與測試用；不可以拿來做「先看再拿」的判斷。"""
    try:
        with hold(name, 0.0, root):
            return True
    except LockBusy:
        return False
