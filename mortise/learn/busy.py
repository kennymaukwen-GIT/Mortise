"""伺服器忙不忙（規格 2.1、3.6）：state/busy.json 心跳檔，夜間流程靠它判斷「閒置 30 分鐘、沒有轉檔在跑」。

- 伺服器程序裡一個 Heartbeat：每個網頁請求呼叫 request()（最多每 request_every_s 秒寫一次檔），
  轉檔開始、結束呼叫 job_started()、job_finished()（每次都寫）。
- 檔案只有時間（epoch 秒）與數字：{"last_request", "running", "last_job_end", "updated", "pid"}。
  工作 id 只放在記憶體裡（用來算「現在有幾份在跑」，同一份重複呼叫不會重複計算），不寫進檔案。
- 寫檔一律「暫存檔 → 改名」：夜間流程讀到的永遠是完整的檔。
- 伺服器當掉時 running 可能停在 1：讀的時候看 pid，那個程序已經不在了 → 當成沒有轉檔在跑。
"""

from __future__ import annotations

import json
import os
import threading
import time
from typing import Optional

from . import paths
from .schema import BusyState


class Heartbeat:
    def __init__(self, root: paths.Root = None, *, request_every_s: float = 10.0) -> None:
        # root=None：每次寫檔時才決定學習資料夾（測試會換 MORTISE_LEARN）
        self._root = root
        self._every = float(request_every_s)
        self._lock = threading.Lock()
        self._running: set[str] = set()
        self._last_request: Optional[float] = None
        self._last_job_end: Optional[float] = None
        self._last_write = float("-inf")

    def _write(self, now: float) -> None:
        state = BusyState(last_request=self._last_request, running=len(self._running), last_job_end=self._last_job_end,
                          updated=now, pid=os.getpid())
        data = json.dumps(state.model_dump(mode="json"), sort_keys=True, separators=(",", ":")) + "\n"
        try:
            paths.atomic_write(paths.busy_file(self._root), data, fsync=False)  # 心跳掉一次沒關係，不必每次 fsync
            self._last_write = now
        except OSError:
            pass  # 學習資料夾寫不進去不該讓網頁請求失敗；夜間流程看不到心跳時自己會保守處理

    def request(self) -> None:
        """一個網頁請求。距離上次寫檔不到 request_every_s 秒就只更新記憶體。"""
        now = time.time()
        with self._lock:
            self._last_request = now
            if now - self._last_write >= self._every:
                self._write(now)

    def job_started(self, job_id: str) -> None:
        now = time.time()
        with self._lock:
            self._running.add(str(job_id))
            self._write(now)

    def job_finished(self, job_id: str) -> None:
        now = time.time()
        with self._lock:
            self._running.discard(str(job_id))
            self._last_job_end = now
            self._write(now)

    @property
    def running(self) -> int:
        with self._lock:
            return len(self._running)


def _alive(pid: Optional[int]) -> bool:
    if not pid or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # 程序在，只是不是我們的
    except OSError:
        return True
    return True


def read(root: paths.Root = None) -> dict:
    """{"last_request": float|None, "running": int, "last_job_end": float|None, "updated": float|None}。
    檔案不存在或讀不懂 → 全部 None、running 0。寫檔的伺服器程序已經不在 → running 當 0。"""
    out = {"last_request": None, "running": 0, "last_job_end": None, "updated": None}
    try:
        raw = json.loads(paths.busy_file(root).read_text(encoding="utf-8"))
        st = BusyState.model_validate(raw)
    except (OSError, UnicodeDecodeError, ValueError):
        return out
    out.update(last_request=st.last_request, running=int(st.running), last_job_end=st.last_job_end, updated=st.updated)
    if out["running"] and st.pid is not None and not _alive(st.pid):
        out["running"] = 0
    return out


def idle_minutes(root: paths.Root = None, *, now: Optional[float] = None) -> Optional[float]:
    """閒置了幾分鐘：有轉檔在跑 → 0；從沒寫過心跳 → None（呼叫端自己決定怎麼當）。
    否則是「現在 − 最後一次動靜（網頁請求、轉檔結束、或心跳檔最後一次更新，取最晚的）」。"""
    r = read(root)
    if r["running"] > 0:
        return 0.0
    marks = [v for v in (r["last_request"], r["last_job_end"], r["updated"]) if v is not None]
    if not marks:
        return None
    t = time.time() if now is None else float(now)
    return max(0.0, (t - max(marks)) / 60.0)
