"""花費帳本：所有 Claude 呼叫的錢，一律「先預扣、再結算」，記在同一本帳裡。

為什麼要有這本帳（以前的做法會少算、會超支）：
- 以前每建立一個 Pipeline，花費就從 0 開始算；同一份文件重跑幾次，上限就形同虛設。
  現在錢記在檔案裡（單次指令列：<工作>/ai/costs.jsonl；伺服器：學習資料夾的 costs/costs-YYYYMM.jsonl），
  同一份工作不論建了幾個 Pipeline、同時有幾個在跑，讀的都是同一本帳。
- 以前是「呼叫前看已花多少」，最後一次呼叫可能把上限衝破；現在呼叫前先預扣「最壞情況」的金額，
  扣了會超過上限就不呼叫。
- 以前逾時、連線錯誤記 0 元；但伺服器那邊可能已經算錢了。現在這兩種一律照預扣金額結算。
- 以前只算輸入與輸出；現在快取寫入、快取讀取、拒答後改由備援模型回答的每一段都算，各段用各自模型的價格。

這個檔屬於引擎，只用標準函式庫（不可以 import mortise.learn）。帳本寫在哪、上限多少，由呼叫的人傳進來。
帳本裡只有金額、用途、token 數、工作編號與來源（擁有者／區網），沒有任何文件內容。

檔案鎖：costs.lock（fcntl.flock；程序死掉會自動放開）。預扣時最多等 lock_wait_s 秒（預設 0.15 秒：
加上讀帳本、寫紀錄的時間，整次放棄仍在 200 毫秒內），等不到就放棄這次呼叫，不卡住轉檔；結算時最多等 5 秒，等不到也照樣寫（一次 O_APPEND 寫入一整列，不會漏記）。
"""

from __future__ import annotations

import json
import logging
import math
import os
import secrets
import struct
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Iterator, Optional

try:  # macOS 與 Linux 都有；沒有的平台只剩同一個程序內的執行緒鎖
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None  # type: ignore[assignment]

log = logging.getLogger(__name__)

# 價格表（美元／每百萬 token）。2026-12-07 依 claude-api 技能查證：
#   claude-opus-5-5：輸入 4、輸出 20、快取讀取 0.20；快取寫入是輸入價的 1.25 倍（5 分鐘）或 2 倍（1 小時）。
#   拒答時的備援（fallbacks="default"）依拒答類別改由別的模型回答，文件寫到的例子是 claude-opus-4-8，
#   所以把它與同價位的 claude-opus-5 一起放進來（輸入 5、輸出 25、快取讀取是輸入價的 0.1 倍）。
#   表裡沒有的模型，一律用表裡（與設定檔單價）最貴的價格算：寧可多算，不可少算。
# 價格改了就改這裡；不放進 default.toml（那會改掉引擎版本與③④的快取鍵）。
PRICES: dict[str, dict[str, float]] = {
    "claude-opus-5-5": {"input": 4.0, "output": 20.0, "cache_write": 5.0, "cache_write_1h": 8.0, "cache_read": 0.20},
    "claude-opus-5": {"input": 5.0, "output": 25.0, "cache_write": 6.25, "cache_write_1h": 10.0, "cache_read": 0.50},
    "claude-opus-4-8": {"input": 5.0, "output": 25.0, "cache_write": 6.25, "cache_write_1h": 10.0, "cache_read": 0.50},
}

# 一張圖最多算多少 token：長邊超過 2576 像素或超過 4784 個視覺 token 的圖，伺服器會先縮小（claude-api 技能）。
IMAGE_TOKENS_MAX = 4784
# 每次請求另外多算的固定 token（角色標記、結構化輸出注入的說明等），寧可多估
REQUEST_OVERHEAD_TOKENS = 500

# 結算時最多等鎖幾秒；等不到也照樣寫（不可以漏記）
SETTLE_WAIT_S = 5.0
PIPELINE_LOCK_WAIT_S = 0.15  # 預扣等鎖的上限（秒）：規格要求帳本鎖被佔住時 200 毫秒內放棄；0.2 秒加上其他步驟會超過一點點（量到 202 毫秒）

KINDS = ("reserve", "settle", "refused")
BILLS = ("usage", "reserved", "none")


@dataclass(frozen=True)
class Limits:
    """上限（美元）。None 表示不設這一項。只有用途以 scope 開頭的花費才受這些上限管、也才算進累計。"""

    per_document_usd: Optional[float] = None  # 同一份工作的累計（[ai].max_cost_per_document_usd）
    monthly_usd: Optional[float] = None  # 本月（UTC）累計
    daily_usd: Optional[float] = None  # 今天（UTC）累計
    lan_daily_usd: Optional[float] = None  # 區網上傳（origin == "lan"）今天（UTC）累計
    scope: str = "pipeline:"


@dataclass(frozen=True)
class Usage:
    """一段回答的實際用量。發生備援時一次呼叫有好幾段，各段各用自己模型的價格。"""

    model: str = ""
    input: int = 0
    output: int = 0
    cache_write: int = 0  # 寫進快取的輸入 token（含 1 小時的那一部分）
    cache_read: int = 0
    cache_write_1h: int = 0  # cache_write 裡面屬於 1 小時快取的部分（價格較高）；帳本列只記總數


@dataclass(frozen=True)
class Reservation:
    ok: bool
    id: str  # 16 碼十六進位；ok 為假時是 ""
    usd: float
    reason: str  # ok 時 ""；否則 "per_document"、"monthly"、"daily"、"lan_daily"、"lock_busy"、"io_error"
    purpose: str
    job: Optional[str]
    origin: str
    model: str
    t: str = ""  # 預扣的時間；結算列寫進同一個月檔（跨月不會被算兩次）


# ---------------------------------------------------------------- 價格與估算


def _cfg_prices(cfg: Optional[dict]) -> Optional[dict[str, float]]:
    if not cfg:
        return None
    try:
        p_in = float(cfg.get("price_input_per_mtok"))
        p_out = float(cfg.get("price_output_per_mtok"))
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(p_in) and math.isfinite(p_out)):
        return None
    return {"input": p_in, "output": p_out, "cache_write": 1.25 * p_in, "cache_write_1h": 2.0 * p_in, "cache_read": 0.1 * p_in}


def _full(p: dict[str, float]) -> dict[str, float]:
    """補齊缺的欄位（只給輸入、輸出的價格表也能用）。"""
    p_in = float(p.get("input", 0.0))
    return {
        "input": p_in,
        "output": float(p.get("output", 0.0)),
        "cache_write": float(p.get("cache_write", 1.25 * p_in)),
        "cache_write_1h": float(p.get("cache_write_1h", max(2.0 * p_in, float(p.get("cache_write", 0.0))))),
        "cache_read": float(p.get("cache_read", 0.1 * p_in)),
    }


def ceiling_prices(prices: Optional[dict] = None, cfg: Optional[dict] = None) -> dict[str, float]:
    """價格表與設定檔單價裡，每一項各取最貴的。預扣與「表裡沒有的模型」都用它。"""
    table = [_full(p) for p in (prices if prices is not None else PRICES).values()]
    c = _cfg_prices(cfg)
    if c:
        table.append(c)
    if not table:
        raise ValueError("價格表是空的")
    return {k: max(p[k] for p in table) for k in ("input", "output", "cache_write", "cache_write_1h", "cache_read")}


def price_of(model: str, prices: Optional[dict] = None, cfg: Optional[dict] = None) -> dict[str, float]:
    table = prices if prices is not None else PRICES
    if model in table:
        return _full(table[model])
    return ceiling_prices(prices, cfg)


def worst_case_usd(est_input_tokens: int, max_tokens: int, *, fallback_segments: int = 1, prices: Optional[dict] = None, cfg: Optional[dict] = None) -> float:
    """預扣的金額：(1 + 備援最多段數) × (估計輸入 × 最貴的輸入價 + max_tokens × 最貴的輸出價)。"""
    c = ceiling_prices(prices, cfg)
    segs = 1 + max(0, int(fallback_segments))
    return segs * (max(0, int(est_input_tokens)) * c["input"] + max(0, int(max_tokens)) * c["output"]) / 1e6


def usage_cost(usage: list[Usage], prices: Optional[dict] = None, cfg: Optional[dict] = None) -> float:
    """實際用量的金額：每一段用那一段模型的價格；輸入、輸出、快取寫入（5 分鐘與 1 小時分開）、快取讀取都算。"""
    total = 0.0
    for u in usage or []:
        p = price_of(u.model, prices, cfg)
        w1h = min(max(0, u.cache_write_1h), max(0, u.cache_write))
        total += (
            max(0, u.input) * p["input"]
            + max(0, u.output) * p["output"]
            + (max(0, u.cache_write) - w1h) * p["cache_write"]
            + w1h * p["cache_write_1h"]
            + max(0, u.cache_read) * p["cache_read"]
        )
    return total / 1e6


def empty_usage(usage: Optional[list[Usage]]) -> bool:
    """沒有用量，或每一段的輸入、輸出、快取寫入、快取讀取全是 0（供應商沒有回用量）。這種結算不可以記成 0 元。"""
    return not any(max(0, u.input) + max(0, u.output) + max(0, u.cache_write) + max(0, u.cache_read) > 0 for u in usage or [])


def image_tokens(png: Optional[bytes]) -> int:
    """一張 PNG 大約算多少 token（寬×高÷750，上限 IMAGE_TOKENS_MAX）。讀不出尺寸就用上限。"""
    if not png:
        return 0
    if len(png) >= 24 and png[:8] == b"\x89PNG\r\n\x1a\n" and png[12:16] == b"IHDR":
        w, h = struct.unpack(">II", png[16:24])
        if w > 0 and h > 0:
            return min(IMAGE_TOKENS_MAX, math.ceil(w * h / 750))
    return IMAGE_TOKENS_MAX


def estimate_input_tokens(system: str, text: str, image_png: Optional[bytes] = None, schema: Optional[dict] = None) -> int:
    """估計輸入 token 數（寧可多估）：文字一律以 UTF-8 的位元組數當 token 數（一個 token 至少一個位元組），
    再加上圖、JSON 綱要與固定的額外量。"""
    n = len((system or "").encode("utf-8")) + len((text or "").encode("utf-8"))
    if schema is not None:
        n += len(json.dumps(schema, ensure_ascii=False, sort_keys=True).encode("utf-8"))
    return n + image_tokens(image_png) + REQUEST_OVERHEAD_TOKENS


# ---------------------------------------------------------------- 帳本


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _month_of(t_iso: str) -> str:
    return t_iso[:4] + t_iso[5:7]


class CostLedger:
    """花費帳本。

    path=None：只放在記憶體（單元測試用）。monthly=False：path 就是帳本檔（例如 <工作>/ai/costs.jsonl）；
    monthly=True：path 是資料夾，列寫進 path/costs-YYYYMM.jsonl（UTC 月份）。
    lock 為 None 時用 path 旁邊的 costs.lock。檔案與資料夾第一次寫入時才建立。執行緒安全；
    不同程序、同一個程序裡的不同帳本物件，只要指向同一個鎖檔，就互相排斥。
    now：取得目前時間的函式（測試用來模擬換日、換月）。
    single_job=True：這本帳只屬於一份工作（單次指令列的 <工作>/ai/costs.jsonl）：每份文件的上限加總整本帳，
    不看列上記的工作編號（工作資料夾改名或搬家後編號跟著變，累計也照樣接著算）。
    結算列寫不進檔案（磁碟滿了、權限被改）時不丟例外：先留在記憶體裡照樣算進累計，下次預扣或結算時再補寫。
    """

    def __init__(
        self,
        path: Optional[Path],
        lock: Optional[Path] = None,
        limits: Limits = Limits(),
        *,
        monthly: bool = False,
        lock_wait_s: float = PIPELINE_LOCK_WAIT_S,
        now: Optional[Callable[[], datetime]] = None,
        single_job: bool = False,
    ) -> None:
        self.path = Path(path) if path is not None else None
        self.monthly = bool(monthly)
        self.single_job = bool(single_job)
        if lock is None and self.path is not None:
            lock = self.path.parent / "costs.lock"
        self.lock = Path(lock) if lock is not None else None
        self.limits = limits
        self.lock_wait_s = lock_wait_s
        self._now = now or _utcnow
        self._tlock = threading.Lock()  # 這個物件自己的狀態（快取、記憶體帳本）
        self._mem: list[dict] = []
        self._cache: dict[Path, tuple[int, int, list[dict]]] = {}  # 檔案 →（inode、讀到的位置、列）
        self._settled: set[str] = set()
        self._pending: list[tuple[dict, Optional[str]]] = []  # 寫不進檔案的結算列（列, 月份依據的時間），下次再補寫

    # ---------- 鎖 ----------
    @contextmanager
    def _locked(self, wait_s: Optional[float]) -> Iterator[bool]:
        """拿鎖：先拿這個物件的執行緒鎖，再拿 costs.lock 的 flock。wait_s=None 一直等。拿不到 → 交出 False。"""
        deadline = None if wait_s is None else time.monotonic() + max(0.0, wait_s)
        got_t = self._tlock.acquire() if wait_s is None else self._tlock.acquire(timeout=max(0.0, wait_s))
        if not got_t:
            yield False
            return
        fd = None
        got = True
        try:
            if self.lock is not None and fcntl is not None:
                self.lock.parent.mkdir(parents=True, exist_ok=True)
                fd = os.open(self.lock, os.O_RDWR | os.O_CREAT, 0o600)
                got = False
                while True:
                    try:
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        got = True
                        break
                    except (BlockingIOError, PermissionError):
                        pass
                    if deadline is not None:
                        left = deadline - time.monotonic()
                        if left <= 0:
                            break
                        time.sleep(min(0.005, left))
                    else:
                        time.sleep(0.005)
            yield got
        finally:
            if fd is not None:
                if got:
                    try:
                        fcntl.flock(fd, fcntl.LOCK_UN)
                    except OSError:
                        pass
                os.close(fd)
            self._tlock.release()

    # ---------- 檔案 ----------
    def _file_for(self, t_iso: str) -> Optional[Path]:
        if self.path is None:
            return None
        if self.monthly:
            return self.path / f"costs-{_month_of(t_iso)}.jsonl"
        return self.path

    def _files(self, since: Optional[str] = None) -> list[Path]:
        if self.path is None:
            return []
        if not self.monthly:
            return [self.path]
        if not self.path.is_dir():
            return []
        out = []
        for f in sorted(self.path.glob("costs-*.jsonl")):
            ym = f.stem[len("costs-"):]
            if len(ym) == 6 and ym.isdigit() and (since is None or ym >= _month_of(since)):
                out.append(f)
        return out

    def _read(self, f: Path) -> list[dict]:
        """讀一個帳本檔（只讀上次之後新加的部分）。呼叫端要拿著 self._tlock。"""
        try:
            st = f.stat()
        except FileNotFoundError:
            self._cache.pop(f, None)
            return []
        c = self._cache.get(f)
        if c is not None and c[0] == st.st_ino and st.st_size >= c[1]:
            if st.st_size == c[1]:
                return c[2]
            start, rows = c[1], c[2]
        else:
            start, rows = 0, []
        with open(f, "rb") as fh:
            fh.seek(start)
            data = fh.read()
        end = data.rfind(b"\n") + 1  # 最後一列如果還沒寫完，下次再讀
        for line in data[:end].splitlines():
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict):
                rows.append(row)
        self._cache[f] = (st.st_ino, start + end, rows)
        return rows

    def _rows(self, since: Optional[str] = None) -> list[dict]:
        if self.path is None:
            return list(self._mem)
        out: list[dict] = []
        for f in self._files(since):
            out.extend(self._read(f))
        out.extend(row for row, _ in self._pending)  # 還沒補寫進檔案的結算列照樣算
        return out

    def _flush_pending(self) -> None:
        """補寫之前寫不進去的結算列（呼叫端要拿著鎖）。又失敗就留著下次再試，不丟例外。"""
        while self._pending:
            row, month_t = self._pending[0]
            try:
                self._append(row, month_t=month_t)
            except OSError:
                return
            self._pending.pop(0)

    def _append(self, row: dict, month_t: Optional[str] = None) -> None:
        """附加一列。month_t：決定寫進哪個月檔的時間（結算列用預扣那一刻，跟預扣列放在同一個檔）。"""
        f = self._file_for(month_t or row["t"])
        line = (json.dumps(row, ensure_ascii=False) + "\n").encode("utf-8")
        if f is None:
            self._mem.append(row)
            return
        f.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(f, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.write(fd, line)  # 一次寫入一整列：多個程序同時附加也不會交錯
        finally:
            os.close(fd)

    # ---------- 加總 ----------
    @staticmethod
    def _entries(rows: list[dict]) -> Iterator[tuple[dict, float]]:
        """每一筆預扣 →（那一筆的列，算進去的金額）：結算了就用結算金額，還沒結算就用預扣金額。"""
        res: dict[str, list] = {}
        for r in rows:
            k = r.get("kind")
            rid = r.get("id")
            if k not in ("reserve", "settle") or not rid:
                continue
            e = res.setdefault(rid, [None, None])
            e[0 if k == "reserve" else 1] = r
        for rv, st in res.values():
            base = rv if rv is not None else st
            try:
                usd = float((st if st is not None else rv).get("usd") or 0.0)
            except (TypeError, ValueError):
                continue
            yield base, usd

    def _sum(self, rows: list[dict], *, job: Optional[str], scope: Optional[str], origin: Optional[str], since: Optional[str], exact_job: bool = False) -> float:
        """exact_job=True：job 要完全相同（None 也算一種值，只加總沒有工作編號的列）；否則 job=None 表示不分工作。"""
        total = 0.0
        for base, usd in self._entries(rows):
            if (exact_job or job is not None) and base.get("job") != job:
                continue
            if scope is not None and not str(base.get("purpose") or "").startswith(scope):
                continue
            if origin is not None and base.get("origin") != origin:
                continue
            if since is not None and str(base.get("t") or "") < since:
                continue
            total += usd
        return total

    def spent(self, *, job: Optional[str] = None, scope: Optional[str] = None, origin: Optional[str] = None, since: Optional[datetime] = None) -> float:
        """已花的錢：結算過的用結算金額，還沒結算的預扣照預扣金額算（預扣在結算前一律算進去）。"""
        s = _iso(since) if since is not None else None
        with self._tlock:
            return self._sum(self._rows(s), job=job, scope=scope, origin=origin, since=s)

    # ---------- 預扣與結算 ----------
    def _row(self, kind: str, rid: str, t: str, purpose: str, job: Optional[str], origin: str, model: str, usd: float, *, usage: Optional[list[Usage]] = None, bill: Optional[str] = None, reason: Optional[str] = None) -> dict:
        u = usage or []
        return {
            "v": 1, "t": t, "id": rid, "kind": kind, "purpose": purpose, "job": job, "origin": origin, "model": model,
            "input": sum(max(0, x.input) for x in u), "output": sum(max(0, x.output) for x in u),
            "cache_write": sum(max(0, x.cache_write) for x in u), "cache_read": sum(max(0, x.cache_read) for x in u),
            "usd": usd, "bill": bill, "reason": reason,
        }

    def _over(self, rows: list[dict], purpose: str, usd: float, job: Optional[str], origin: str, now: datetime) -> str:
        lim = self.limits
        if not purpose.startswith(lim.scope):
            return ""
        day = _iso(now.replace(hour=0, minute=0, second=0, microsecond=0))
        month = _iso(now.replace(day=1, hour=0, minute=0, second=0, microsecond=0))
        if lim.per_document_usd is not None:
            # 只屬於一份工作的帳本：整本都是這份工作的錢（不看列上的工作編號，資料夾改名也不會歸零）
            spent = (self._sum(rows, job=None, scope=lim.scope, origin=None, since=None) if self.single_job
                     else self._sum(rows, job=job, scope=lim.scope, origin=None, since=None, exact_job=True))
            if spent + usd > lim.per_document_usd:
                return "per_document"
        if lim.monthly_usd is not None and self._sum(rows, job=None, scope=lim.scope, origin=None, since=month) + usd > lim.monthly_usd:
            return "monthly"
        if lim.daily_usd is not None and self._sum(rows, job=None, scope=lim.scope, origin=None, since=day) + usd > lim.daily_usd:
            return "daily"
        if lim.lan_daily_usd is not None and origin == "lan":
            if self._sum(rows, job=None, scope=lim.scope, origin="lan", since=day) + usd > lim.lan_daily_usd:
                return "lan_daily"
        return ""

    def reserve(self, *, purpose: str, usd: float, job: Optional[str], origin: str = "owner", model: str = "") -> Reservation:
        """呼叫前先預扣。拿不到鎖（最多等 lock_wait_s 秒）→ ok=False、reason="lock_busy"，什麼都不寫。
        任何一個上限會被超過 → 寫一列 kind="refused"、回 ok=False。否則寫一列 kind="reserve"。"""
        usd = float(usd)
        if not math.isfinite(usd) or usd < 0:
            raise ValueError("預扣金額必須是有限的非負數")
        now = self._now()
        t = _iso(now)
        try:
            with self._locked(self.lock_wait_s) as ok:
                if not ok:
                    return Reservation(False, "", usd, "lock_busy", purpose, job, origin, model, t)
                self._flush_pending()
                # 每月、每日的上限只要讀這個月的檔；每份文件的上限要看這份工作所有月份的帳
                # （工作最多留 30 天，往回讀到兩個月前的月初就夠）
                start = now - timedelta(days=62) if self.limits.per_document_usd is not None else now
                rows = self._rows(_iso(start.replace(day=1, hour=0, minute=0, second=0, microsecond=0)))
                reason = self._over(rows, purpose, usd, job, origin, now)
                if reason:
                    self._append(self._row("refused", secrets.token_hex(8), t, purpose, job, origin, model, usd, reason=reason))
                    return Reservation(False, "", usd, reason, purpose, job, origin, model, t)
                rid = secrets.token_hex(8)
                self._append(self._row("reserve", rid, t, purpose, job, origin, model, usd))
                return Reservation(True, rid, usd, "", purpose, job, origin, model, t)
        except OSError:
            return Reservation(False, "", usd, "io_error", purpose, job, origin, model, t)

    def settle(self, r: Reservation, usage: Optional[list[Usage]], *, bill: str, prices: Optional[dict] = None, cfg: Optional[dict] = None) -> float:
        """結算一筆預扣。bill："usage" 以實際用量算（備援各段各用自己模型的價格）；
        "reserved" 以預扣金額結算（逾時、連線錯誤：假設伺服器已經算錢）；"none" 記 0（確定沒有送出或沒有計費）。
        說是照用量、卻沒有用量或各段的 token 全是 0（供應商沒回用量）：不可以記成 0 元，改照預扣金額結算，
        列上記 bill="reserved"、reason="empty_usage"。
        等鎖最多 5 秒，等不到也照樣寫。寫不進檔案也不丟例外（留在記憶體、下次補寫）：付了錢的回答照樣用。回傳結算金額。"""
        if bill not in BILLS:
            raise ValueError(f"不認得的結算方式：{bill}")
        if not r.ok:
            return 0.0
        reason = None
        if bill == "usage" and empty_usage(usage):
            bill, reason = "reserved", "empty_usage"
        if bill == "usage":
            usd = usage_cost(usage or [], prices, cfg)
        elif bill == "reserved":
            usd = r.usd
        else:
            usd = 0.0
        model = next((u.model for u in reversed(usage or []) if u.model), r.model)
        row = self._row("settle", r.id, _iso(self._now()), r.purpose, r.job, r.origin, model, usd, usage=usage if bill == "usage" else None, bill=bill, reason=reason)
        queued = False
        try:
            with self._locked(SETTLE_WAIT_S):  # 等不到鎖也照樣寫：一次 O_APPEND 寫一整列，不會跟別人的列交錯
                if r.id in self._settled:
                    return 0.0
                self._settled.add(r.id)
                self._pending.append((row, r.t or None))
                queued = True
                self._flush_pending()  # 寫不進去的留在 _pending，不丟例外
        except OSError:  # 連鎖檔都開不了（磁碟滿了、權限被改）：不拿檔案鎖，結算列先留在記憶體
            if not queued:
                with self._tlock:
                    if r.id in self._settled:
                        return 0.0
                    self._settled.add(r.id)
                    self._pending.append((row, r.t or None))
        if self._pending:
            log.warning("花費帳本寫不進去，%d 筆結算先記在記憶體，下次預扣或結算時再補寫。", len(self._pending))
        return usd

    def mark_deleted(self, job: str) -> int:
        """刪除工作時：鎖內（一直等）把這份工作的列的 "job" 改成 "deleted"（重寫，先寫暫存檔再改名）。
        金額保留，每月的總額才算得對。回傳改了幾列。"""
        n = 0
        with self._locked(None):
            for row, _ in self._pending:  # 還沒補寫進檔案的結算列也一樣改（補寫時不可以再寫出工作編號）
                if row.get("job") == job:
                    row["job"] = "deleted"
                    n += 1
            if self.path is None:
                for row in self._mem:
                    if row.get("job") == job:
                        row["job"] = "deleted"
                        n += 1
                return n
            for f in self._files(None):
                try:
                    raw = f.read_bytes()
                except FileNotFoundError:
                    continue
                out = []
                changed = 0
                for line in raw.splitlines():
                    try:
                        row = json.loads(line)
                    except ValueError:
                        out.append(line)
                        continue
                    if isinstance(row, dict) and row.get("job") == job:
                        row["job"] = "deleted"
                        changed += 1
                        out.append(json.dumps(row, ensure_ascii=False).encode("utf-8"))
                    else:
                        out.append(line)
                if changed:
                    tmp = f.with_name(f.name + f".tmp{os.getpid()}")
                    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                    try:
                        os.write(fd, b"".join(x + b"\n" for x in out))
                        os.fsync(fd)
                    finally:
                        os.close(fd)
                    os.replace(tmp, f)
                    self._cache.pop(f, None)
                    n += changed
        return n
