"""學習資料夾的位置與裡面每個檔的路徑（規格 2.4）。

學習資料夾（以下稱「根」）預設放在使用者資料夾裡不會被雲端同步的地方：
  - macOS：~/Library/Application Support/Mortise/learn
  - 其他系統：$XDG_DATA_HOME/mortise/learn（沒設 XDG_DATA_HOME 就是 ~/.local/share/mortise/learn）
  - 環境變數 MORTISE_LEARN 可以改（優先於上面兩個）。
理由：專案資料夾常放在桌面或「文件」底下，開了 iCloud「桌面與文件」同步就會被同步上雲。

規矩：
  - 所有函式的 root=None 表示「呼叫當下」的 root()，不可以在 import 或建構時就固定下來
    （伺服器的 JobManager 在 import 時就建立，而測試每一個都換 MORTISE_LEARN）。
  - 這裡的函式只算路徑，不建立資料夾；要建立用 ensure()。寫檔一律用 atomic_write()（先寫暫存檔再改名）。
  - 時間一律 UTC；月檔用 UTC 月份（"YYYYMM"）。

這個模組不屬於引擎：引擎（mortise/ 底下除了 api、eval、learn、cli.py）不可以 import 它。
"""

from __future__ import annotations

import hashlib
import os
import re
import secrets
import sys
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Optional, Union

ENV = "MORTISE_LEARN"

# 帳本的種類（ledger/<種類>-YYYYMM.jsonl）
LEDGER_KINDS = ("decisions", "answers", "shadow", "events", "health")
# 四把鎖（locks/<名稱>.lock；規格 2.4）
LOCK_NAMES = ("nightly", "ledger", "costs", "registry")
# ensure() 會建的子資料夾
SUBDIRS = ("ledger", "costs", "groups", "registry", "models", "datasets", "synth", "runs", "baselines", "state", "locks")

Root = Optional[Union[str, Path]]


def root() -> Path:
    """學習資料夾的位置（不建立）。MORTISE_LEARN 優先；否則依作業系統的預設位置。"""
    env = os.environ.get(ENV, "").strip()
    if env:
        return Path(env).expanduser()
    home = Path.home()
    if sys.platform == "darwin":
        return home / "Library" / "Application Support" / "Mortise" / "learn"
    xdg = os.environ.get("XDG_DATA_HOME", "").strip()
    base = Path(xdg).expanduser() if xdg else home / ".local" / "share"
    return base / "mortise" / "learn"


def _r(r: Root) -> Path:
    return Path(r).expanduser() if r is not None else root()


def ensure(root: Root = None) -> Path:
    """建立根與子資料夾（新建的權限 0700：裡面雖然沒有文件內容，仍只給自己看）。回傳根。
    根是這次才建的 → 也是 0700（審查 F7：原本用預設的 umask，變成 0755，別的使用者看得到裡面有哪些資料夾）；
    根原本就在（例如 MORTISE_LEARN 指到使用者自己建的資料夾）→ 不改它的權限。上層的資料夾照系統預設。"""
    base = _r(root)
    if not base.exists():
        base.parent.mkdir(parents=True, exist_ok=True)
        try:
            base.mkdir(mode=0o700)
        except FileExistsError:
            pass  # 別的程序剛好同時建好了：當作原本就在
        else:
            try:
                os.chmod(base, 0o700)  # mkdir 的權限會被 umask 再遮一次（例如 umask 0277 會變成 0500）
            except OSError:
                pass
    for name in SUBDIRS:
        d = base / name
        if not d.exists():
            d.mkdir(mode=0o700, parents=True, exist_ok=True)
    return base


# ---------------------------------------------------------------- 時間與月份


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(t: Optional[datetime] = None) -> str:
    """UTC、ISO 8601、尾端 Z、到秒（帳本與事件的 "t" 欄）。"""
    t = t or utcnow()
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(s: str) -> datetime:
    """iso() 的反函式（也接受沒有 Z、帶時區或帶小數秒的寫法）。看不懂 → ValueError。"""
    t = str(s).strip()
    if t.endswith("Z"):
        t = t[:-1] + "+00:00"
    d = datetime.fromisoformat(t)
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.astimezone(timezone.utc)


_MONTH = re.compile(r"^\d{6}$")


def month_of(t: Optional[Union[datetime, str]] = None) -> str:
    """"YYYYMM"（UTC）。t 可以是 datetime 或 iso() 的字串；None 是現在。"""
    if isinstance(t, str):
        t = parse_iso(t)
    t = t or utcnow()
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    return t.astimezone(timezone.utc).strftime("%Y%m")


# ---------------------------------------------------------------- 各檔的路徑


def ledger_dir(root: Root = None) -> Path:
    return _r(root) / "ledger"


def ledger_file(kind: str, month: Optional[str] = None, root: Root = None) -> Path:
    """ledger/<種類>-YYYYMM.jsonl。kind ∈ decisions|answers|shadow|events|health。"""
    if kind not in LEDGER_KINDS:
        raise ValueError(f"沒有這種帳本：{kind}")
    m = month or month_of()
    if not _MONTH.match(m):
        raise ValueError(f"月份要寫成 YYYYMM：{m}")
    return ledger_dir(root) / f"{kind}-{m}.jsonl"


def lock_file(name: str, root: Root = None) -> Path:
    """locks/<名稱>.lock；name ∈ nightly|ledger|costs|registry。"""
    if name not in LOCK_NAMES:
        raise ValueError(f"沒有這把鎖：{name}")
    return _r(root) / "locks" / f"{name}.lock"


def costs_dir(root: Root = None) -> Path:
    """花費帳本的資料夾（給 mortise.ai.budget.CostLedger(monthly=True)）。"""
    return _r(root) / "costs"


def settings_file(root: Root = None) -> Path:
    return _r(root) / "learn.toml"


def tombstones_file(root: Root = None) -> Path:
    return _r(root) / "tombstones.jsonl"


def groups_index(root: Root = None) -> Path:
    return _r(root) / "groups" / "index.jsonl"


def registry_dir(root: Root = None) -> Path:
    return _r(root) / "registry"


def active_file(root: Root = None) -> Path:
    return registry_dir(root) / "active.json"


def revoked_file(root: Root = None) -> Path:
    return registry_dir(root) / "revoked.json"


def history_file(root: Root = None) -> Path:
    return registry_dir(root) / "history.jsonl"


def models_dir(root: Root = None) -> Path:
    return _r(root) / "models"


_SAFE_PART = re.compile(r"^[A-Za-z0-9_.@\-]+$")


def model_dir(slot: str, model_id: str, root: Root = None) -> Path:
    """models/<判斷點>/<模型 id>。名稱只准英數與 _ . @ -（不讓任何字串拼出別的路徑）。"""
    for part in (slot, model_id):
        if not _SAFE_PART.match(str(part)) or str(part) in (".", ".."):
            raise ValueError(f"判斷點或模型 id 有不允許的字元：{part!r}")
    return models_dir(root) / slot / model_id


def datasets_dir(root: Root = None) -> Path:
    return _r(root) / "datasets"


def synth_dir(root: Root = None) -> Path:
    return _r(root) / "synth"


def runs_dir(root: Root = None) -> Path:
    return _r(root) / "runs"


def baselines_dir(root: Root = None) -> Path:
    return _r(root) / "baselines"


def state_dir(root: Root = None) -> Path:
    return _r(root) / "state"


def busy_file(root: Root = None) -> Path:
    return state_dir(root) / "busy.json"


def owner_token_file(root: Root = None) -> Path:
    return state_dir(root) / "owner_token"


_DM = re.compile(r"-dm[0-9a-f]+$")


def strip_dm(engine: str) -> str:
    """去掉引擎版本尾端的 -dm<雜湊>（金絲雀指紋與模型組無關：它量的是「沒有模型時」的特徵）。"""
    return _DM.sub("", str(engine))


def canary_file(engine: str, machine: str, root: Root = None) -> Path:
    """state/canary/<不含 -dm 的引擎版本>__<機器指紋雜湊>.json，內容 {"fingerprint": "..."}（資料站寫）。"""
    e, m = strip_dm(engine), str(machine)
    for part in (e, m):
        if not _SAFE_PART.match(part.replace("+", "_")):
            raise ValueError(f"引擎版本或機器指紋有不允許的字元：{part!r}")
    return state_dir(root) / "canary" / f"{e}__{m}.json"


# ---------------------------------------------------------------- 鹽


_SALT_CACHE: dict[tuple[str, int, int], bytes] = {}
_SALT_LOCK = threading.Lock()
SALT_BYTES = 32


def salt(root: Root = None) -> bytes:
    """state/salt：第一次用時產生 32 位元組亂數（權限 0600），之後不變。
    墓碑、群組索引、事件裡的工作雜湊都用它：沒有這個檔，就算知道工作編號也算不出帳本裡對應的值。
    兩個程序同時第一次用：以 O_EXCL 建檔，輸的那一個讀贏家寫的值（不會各用各的鹽）。"""
    f = state_dir(root) / "salt"
    with _SALT_LOCK:
        try:
            st = f.stat()
            key = (str(f), st.st_ino, st.st_mtime_ns)
            hit = _SALT_CACHE.get(key)
            if hit is not None:
                return hit
        except FileNotFoundError:
            f.parent.mkdir(parents=True, exist_ok=True)
            value = secrets.token_bytes(SALT_BYTES)
            tmp = f.with_name(f".salt.{os.getpid()}.{threading.get_ident()}.tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                os.write(fd, value)
                os.fsync(fd)
            finally:
                os.close(fd)
            try:
                os.link(tmp, f)  # 原子地「不存在才建立」：已經有人建好了就用對方的
            except FileExistsError:
                pass
            finally:
                os.unlink(tmp)
        data = f.read_bytes()
        if len(data) != SALT_BYTES:
            raise RuntimeError("學習資料夾的 state/salt 壞了（長度不對）；請不要手動改這個檔")
        st = f.stat()
        _SALT_CACHE[(str(f), st.st_ino, st.st_mtime_ns)] = data
        return data


def salted(value: str, root: Root = None) -> str:
    """sha256(鹽 + value 的 UTF-8) 的前 16 碼。用來在帳本、墓碑、群組索引裡代表工作或文件，不存原值。"""
    return hashlib.sha256(salt(root) + str(value).encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------- iCloud 路徑警告


def sync_warnings(paths: Iterable[Union[str, Path]]) -> list[str]:
    """任何路徑落在 ~/Library/Mobile Documents/、~/Desktop、~/Documents 底下 → ["icloud_path"]（可能被 iCloud 同步）。
    第一期只看路徑；同步有沒有真的開，要在 Mac 上實測（規格 2.4）。"""
    home = Path.home()
    risky = [home / "Library" / "Mobile Documents", home / "Desktop", home / "Documents"]
    for p in paths:
        if p is None:
            continue
        try:
            q = Path(p).expanduser().resolve()
        except (OSError, RuntimeError):
            q = Path(p).expanduser().absolute()
        for r in risky:
            try:
                q.relative_to(r.resolve())
                return ["icloud_path"]
            except (ValueError, OSError, RuntimeError):
                continue
    return []


# ---------------------------------------------------------------- 原子寫檔


def atomic_write(path: Union[str, Path], data: Union[bytes, str], *, mode: int = 0o600, fsync: bool = True) -> Path:
    """先寫同一個資料夾裡的暫存檔、fsync、再改名蓋掉：讀的人永遠只看到完整的舊檔或完整的新檔；
    程序在任何一步被殺掉都不會留下半個檔（最多留下一個以 . 開頭的暫存檔）。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    raw = data.encode("utf-8") if isinstance(data, str) else bytes(data)
    fd, tmp = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
    try:
        try:
            os.fchmod(fd, mode)
        except (AttributeError, OSError):
            pass
        view = memoryview(raw)
        while view:
            n = os.write(fd, view)
            view = view[n:]
        if fsync:
            os.fsync(fd)
        os.close(fd)
        fd = -1
        os.replace(tmp, target)
        if fsync:
            try:
                dfd = os.open(target.parent, os.O_RDONLY)
                try:
                    os.fsync(dfd)
                finally:
                    os.close(dfd)
            except OSError:
                pass
    except BaseException:
        if fd >= 0:
            os.close(fd)
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return target
