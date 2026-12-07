"""現在用誰（規格 2.5）：讀 registry/active.json 與停用名單、算出一份工作該用的模型組、判斷模型是否過期。

- active.json 是唯一的「現在用誰」指標；換上與退回由上線站的 registry.py 在 registry 鎖內「寫暫存檔 → 改名」。
  這裡另外提供 write_active() 給它用（同樣的寫法集中在一處；鍵排序，所以退回時寫回的位元組與當初完全相同）。
- 建工作時 current_pins() 把當下的模型組抄進 job.json 的 "models"；之後每次重跑都用 models_for_job(釘住的那組)。
- models_for_job 逐項濾掉：在停用名單上的；active.json 同一格目前是同一個模型而且「暫停」的；過期的；載入檢查不過的。
  停用名單存在卻讀不懂 → 整組不用（寧可回到規則，不冒用到停用模型的險）。
- 過期（規格 2.5）：模型包的 upstream 記六樣，任何一樣跟目前這台機器、這個引擎不同就過期：
  ①到⑤的階段版本、①到⑤用到的設定段落的雜湊、-ocr 與 -uv 片段、本機字型清單指紋、金絲雀特徵指紋、特徵表版本 schema。
  還沒算過金絲雀指紋 → 視為過期（canary_unknown），等夜間流程算好。

環境變數 MORTISE_MODELS="none"（示範腳本第 8 步的對照組）：current_pins() 回 {}，models_for_job() 也一律回空的模型組。
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import threading
from pathlib import Path
from typing import Any, Callable, Optional, Union

from mortise.decide.model import EMPTY_MODELS, ModelLoadError, ModelSet, load_pack, model_set_from_pins
from mortise.decide.slots import SLOTS

from . import locks, paths
from .schema import ActiveFile, RevokedFile

ACTIVE_FORMAT = "mortise.active/2"
PIN_STATES = ("watch", "live")  # 新工作只釘住這兩種狀態的模型
# 規格 2.5 第 2 樣：①到⑤用到的設定段落
UPSTREAM_CFG_SECTIONS = ("input", "page", "page_sizes", "recognize", "structure", "settings", "fonts")
UPSTREAM_STAGES = ("1", "2", "3", "4", "5")

ErrorFn = Callable[[str, str, str], None]


def default_active() -> dict:
    return {"format": ACTIVE_FORMAT, "updated": None, "slots": {}, "settings": {}, "calibration": {}}


def _models_off() -> bool:
    return os.environ.get("MORTISE_MODELS", "").strip().lower() == "none"


def _stat_key(f: Path) -> tuple:
    try:
        s = os.stat(f)
        return (s.st_ino, s.st_mtime_ns, s.st_size)
    except FileNotFoundError:
        return ()
    except OSError:
        return ("err",)


_LOCK = threading.Lock()
_ACTIVE_CACHE: dict[str, tuple[tuple, dict]] = {}
_REVOKED_CACHE: dict[str, tuple[tuple, dict, bool]] = {}


# ---------------------------------------------------------------- active.json


def _load_active(root: paths.Root) -> dict:
    f = paths.active_file(root)
    key = _stat_key(f)
    with _LOCK:
        hit = _ACTIVE_CACHE.get(str(f))
        if hit is not None and hit[0] == key:
            return hit[1]
    data = default_active()
    if key and key != ("err",):
        try:
            raw = json.loads(f.read_text(encoding="utf-8"))
            data = ActiveFile.model_validate(raw).model_dump(mode="json", by_alias=True, exclude_none=False)
        except (OSError, UnicodeDecodeError, ValueError):
            data = default_active()  # 讀不懂 → 當成沒有任何模型（回到規則；上線站的狀態頁另外報錯）
    with _LOCK:
        _ACTIVE_CACHE[str(f)] = (key, data)
    return data


def read_active(root: paths.Root = None) -> dict:
    """active.json 的內容（不存在或讀不懂 → 預設的空清單）。回傳的是複本，可以改。"""
    return copy.deepcopy(_load_active(root))


def active_ok(root: paths.Root = None) -> bool:
    """active.json 不存在、或存在而且格式正確 → True；存在但讀不懂 → False（給狀態頁）。"""
    f = paths.active_file(root)
    if not f.exists():
        return True
    try:
        ActiveFile.model_validate(json.loads(f.read_text(encoding="utf-8")))
        return True
    except (OSError, UnicodeDecodeError, ValueError):
        return False


def encode_active(data: dict) -> bytes:
    """active.json 的位元組：先驗格式，再鍵排序、縮排 1、結尾換行。同樣內容永遠得到同樣位元組（退回時逐位元組相同）。"""
    clean = ActiveFile.model_validate(data).model_dump(mode="json", by_alias=True)
    return (json.dumps(clean, ensure_ascii=False, sort_keys=True, indent=1, allow_nan=False) + "\n").encode("utf-8")


def write_active(data: Union[dict, bytes], root: paths.Root = None, *, wait_s: Optional[float] = 5.0) -> bytes:
    """在 registry 鎖內原子地蓋掉 active.json（暫存檔 → fsync → 改名 → 資料夾 fsync）。讀的人只會看到完整的舊檔或完整的新檔。
    data 可以是 dict（先驗格式）或之前 encode_active 的位元組（退回時原樣寫回）。回傳寫入的位元組。
    history.jsonl 的那一列由呼叫端（registry.py）在同一個鎖內接著寫。拿不到鎖 → locks.LockBusy。"""
    if isinstance(data, (bytes, bytearray)):
        raw = bytes(data)
        ActiveFile.model_validate(json.loads(raw))  # 位元組也驗一次：壞檔不准寫進去
    else:
        raw = encode_active(data)
    with locks.hold("registry", wait_s, root):
        paths.atomic_write(paths.active_file(root), raw)
    return raw


# ---------------------------------------------------------------- 停用名單


def _load_revoked(root: paths.Root) -> tuple[dict, bool]:
    """(停用名單 {模型 id: {"at","reason"}}, 讀得懂嗎)。不存在 → ({}, True)。"""
    f = paths.revoked_file(root)
    key = _stat_key(f)
    with _LOCK:
        hit = _REVOKED_CACHE.get(str(f))
        if hit is not None and hit[0] == key:
            return hit[1], hit[2]
    if not key:
        out, ok = {}, True
    else:
        try:
            raw = json.loads(f.read_text(encoding="utf-8"))
            out = RevokedFile.model_validate(raw).model_dump(mode="json")["models"]
            ok = True
        except (OSError, UnicodeDecodeError, ValueError):
            out, ok = {}, False
    with _LOCK:
        _REVOKED_CACHE[str(f)] = (key, out, ok)
    return out, ok


def read_revoked(root: paths.Root = None) -> dict[str, dict]:
    """停用名單：{模型 id: {"at": …, "reason": …}}。不存在或讀不懂 → {}（讀不懂時 models_for_job 會整組不用）。"""
    return copy.deepcopy(_load_revoked(root)[0])


def revoked_ok(root: paths.Root = None) -> bool:
    return _load_revoked(root)[1]


# ---------------------------------------------------------------- 釘住


def current_pins(root: paths.Root = None) -> dict:
    """給新工作釘住用：active.json 裡 state 是 watch 或 live、而且不在停用名單上的項，
    轉成 job.json 的 "models" 格式 {判斷點: {分組: {"model", "sha256", "tau"}}}。MORTISE_MODELS="none" → {}。"""
    if _models_off():
        return {}
    a = _load_active(root)
    revoked, _ok = _load_revoked(root)
    out: dict[str, dict[str, dict]] = {}
    for slot, by_group in sorted((a.get("slots") or {}).items()):
        for group, e in sorted((by_group or {}).items()):
            if not isinstance(e, dict) or e.get("state") not in PIN_STATES or e.get("model") in revoked:
                continue
            out.setdefault(slot, {})[group] = {"model": e["model"], "sha256": e["sha256"], "tau": e["tau"]}
    return out


# ---------------------------------------------------------------- 上游與過期


_UP_CACHE: dict[str, dict] = {}
_DEFAULT_CFG: list = []


def _cfg_digest(cfg: Any) -> str:
    return hashlib.sha256(json.dumps(cfg.data, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")).hexdigest()[:16]


def _default_cfg() -> Any:
    if not _DEFAULT_CFG:
        from mortise.config import Config

        _DEFAULT_CFG.append(Config.load())
    return _DEFAULT_CFG[0]


def _upstream_base(cfg: Any) -> dict:
    """每個程序、每份設定只算一次（要讀整個原始碼的雜湊、列本機字型，第一次約 1–3 秒）。"""
    d = _cfg_digest(cfg)
    with _LOCK:
        hit = _UP_CACHE.get(d)
    if hit is not None:
        return hit
    from mortise import engine
    from mortise.eval import machine

    base_cfg = cfg.with_models(None)
    comp = engine.components(base_cfg)
    fp = machine.fingerprint()
    st = comp.get("stages") or {}
    up = {
        "stages": {n: str(st.get(f"s{n}")) for n in UPSTREAM_STAGES},
        "cfg": base_cfg.key(*UPSTREAM_CFG_SECTIONS),
        "ocr": str((comp.get("ocr") or {}).get("hash", ""))[:6],
        "uv": str((comp.get("uvdoc") or {}).get("tag", "")),
        "fonts": ((fp.get("fonts") or {}).get("hash")),
        "engine": paths.strip_dm(engine.version_from_components(comp)),  # 金絲雀檔的名字用（不含 -dm）
        "machine": fp.get("hash"),
    }
    with _LOCK:
        _UP_CACHE[d] = up
    return up


def read_canary(engine_version: str, machine: str, root: paths.Root = None) -> Optional[str]:
    """state/canary/<引擎>__<機器>.json 裡的 "fingerprint"；沒有或讀不懂 → None。"""
    f = paths.canary_file(engine_version, machine, root)
    try:
        v = json.loads(f.read_text(encoding="utf-8")).get("fingerprint")
    except (OSError, UnicodeDecodeError, ValueError, AttributeError):
        return None
    return v if isinstance(v, str) and v else None


def current_upstream(cfg: Any = None, root: paths.Root = None) -> dict:
    """規格 2.5 的六樣（schema 是每個判斷點各自的，在 expired_reasons 裡比）：
    {"stages": {"1".."5"}, "cfg", "ocr", "uv", "fonts", "canary"（還沒算過 → None）}，另附 "engine"（不含 -dm）、"machine"。
    前五樣每個程序算一次；金絲雀每次都重讀（夜間流程算好之後，不用重啟伺服器就生效）。"""
    base = _upstream_base(cfg if cfg is not None else _default_cfg())
    up = copy.deepcopy(base)
    up["canary"] = read_canary(base["engine"], str(base["machine"]), root) if base.get("machine") else None
    return up


def expired_reasons(pack: dict, upstream: Optional[dict]) -> list[str]:
    """空清單 = 沒過期。依序可能有："upstream_missing"（模型包或目前的上游缺資料）、"stages"、"cfg"、"ocr"、"uv"、"fonts"、
    "canary_unknown"（目前還沒算過金絲雀指紋）或 "canary"、"schema"。"""
    up = pack.get("upstream") if isinstance(pack, dict) else None
    if not isinstance(up, dict) or not isinstance(upstream, dict):
        return ["upstream_missing"]
    out: list[str] = []
    ps, cs = up.get("stages") or {}, upstream.get("stages") or {}
    if not isinstance(ps, dict) or any(str(ps.get(k)) != str(cs.get(k)) for k in UPSTREAM_STAGES):
        out.append("stages")
    for k in ("cfg", "ocr", "uv", "fonts"):
        if up.get(k) is None or up.get(k) != upstream.get(k):
            out.append(k)
    if upstream.get("canary") is None:
        out.append("canary_unknown")
    elif up.get("canary") != upstream.get("canary"):
        out.append("canary")
    slot = SLOTS.get(str(pack.get("slot")))
    if slot is None or pack.get("schema") != slot.schema:
        out.append("schema")
    return out


# ---------------------------------------------------------------- 一份工作的模型組


_MS_CACHE: dict[tuple, tuple[ModelSet, list[tuple[str, str, str]], dict]] = {}
_MS_CACHE_MAX = 256


def _pack_path(slot: str, mid: str, root: paths.Root) -> Path:
    return paths.models_dir(root) / slot / mid / "model.json"


def _evaluate(pinned: dict, root: paths.Root, upstream: Optional[dict]) -> tuple[ModelSet, list[tuple[str, str, str]], dict]:
    a = _load_active(root)
    revoked, _ok = _load_revoked(root)
    status: dict[str, dict[str, dict]] = {}
    errors: list[tuple[str, str, str]] = []

    def put(slot: str, group: str, mid: str, state: str, reasons: Optional[list[str]] = None) -> None:
        status.setdefault(slot, {})[group] = {"model": mid, "state": state, "reasons": reasons or []}

    def skip(slot: str, group: str, mid: str) -> bool:
        if mid in revoked:
            put(slot, group, mid, "revoked")
            return True
        cur = ((a.get("slots") or {}).get(slot) or {}).get(group)
        if isinstance(cur, dict) and cur.get("model") == mid and cur.get("state") == "suspended":
            put(slot, group, mid, "suspended")
            return True
        try:
            pack = load_pack(_pack_path(slot, mid, root))
        except ModelLoadError:
            return False  # 交給 model_set_from_pins 記 model_error
        reasons = expired_reasons(pack, upstream)
        if reasons:
            put(slot, group, mid, "expired", reasons)
            return True
        return False

    def err(slot: str, group: str, code: str) -> None:
        errors.append((slot, group, code))
        mid = str(((pinned.get(slot) or {}).get(group) or {}).get("model", ""))
        put(slot, group, mid, "error", [code])

    ms = model_set_from_pins(pinned, paths.models_dir(root), skip=skip, on_error=err)
    for m in ms.models:
        put(m.slot, m.group, m.id, "ok")
    return ms, errors, status


def _key(pinned: dict, root: paths.Root, cfg: Any, upstream: Optional[dict]) -> tuple:
    try:
        pk = json.dumps(pinned, sort_keys=True, separators=(",", ":"), default=str)
    except (TypeError, ValueError):
        pk = repr(pinned)
    if upstream is not None:
        uk = "u:" + json.dumps(upstream, sort_keys=True, default=str)
        canary_key: tuple = ()
    else:
        try:
            base = _upstream_base(cfg if cfg is not None else _default_cfg())
            uk = "c:" + _cfg_digest(cfg if cfg is not None else _default_cfg())
            canary_key = _stat_key(paths.canary_file(base["engine"], str(base.get("machine")), root)) if base.get("machine") else ()
        except Exception:  # noqa: BLE001 —— 算不出上游：之後每個模型都當過期；下次呼叫會再試著算
            uk, canary_key = "c:error", ("err",)
    return (str(paths._r(root).absolute()), pk, uk, _stat_key(paths.active_file(root)), _stat_key(paths.revoked_file(root)), canary_key)


def _resolve(pinned: Optional[dict], root: paths.Root, cfg: Any, upstream: Optional[dict]) -> tuple[ModelSet, list, dict]:
    if _models_off() or not pinned or not isinstance(pinned, dict):
        return EMPTY_MODELS, [], {}
    _rev, ok = _load_revoked(root)
    if not ok:  # 停用名單讀不懂：整組不用
        errs = [(s, g, "revoked_unreadable") for s, by in sorted(pinned.items()) if isinstance(by, dict) for g in sorted(by)]
        st = {s: {g: {"model": str((e or {}).get("model", "")), "state": "error", "reasons": ["revoked_unreadable"]}
                  for g, e in by.items()} for s, by in pinned.items() if isinstance(by, dict)}
        return EMPTY_MODELS, errs, st
    key = _key(pinned, root, cfg, upstream)
    with _LOCK:
        hit = _MS_CACHE.get(key)
    if hit is not None:
        return hit
    up = upstream
    if up is None:
        try:
            up = current_upstream(cfg, root)
        except Exception:  # noqa: BLE001 —— 算不出目前的上游：每個模型都當過期（回到規則）
            up = None
    res = _evaluate(pinned, root, up)
    with _LOCK:
        if len(_MS_CACHE) >= _MS_CACHE_MAX:
            _MS_CACHE.clear()
        _MS_CACHE[key] = res
    return res


def models_for_job(pinned: Optional[dict], root: paths.Root = None, *, cfg: Any = None,
                   on_error: Optional[ErrorFn] = None, upstream: Optional[dict] = None) -> ModelSet:
    """一份工作這次該用的模型組（jobs.py 建 Config 時呼叫）。pinned 是 job.json 的 "models"；None 或 {} → 空的模型組。
    逐項濾掉停用、暫停、過期、載入檢查不過的（後者呼叫 on_error(判斷點, 分組, 代碼)，快取命中時照樣呼叫）。
    cfg：算「目前的上游」用的設定（None → 預設設定）；upstream：直接給目前的上游（測試、離線重放用）。
    有快取（以 pinned、active.json、revoked.json、金絲雀檔的狀態與設定為鍵）。"""
    ms, errors, _st = _resolve(pinned, root, cfg, upstream)
    if on_error is not None:
        for slot, group, code in errors:
            on_error(slot, group, code)
    return ms


def pin_status(pinned: Optional[dict], root: paths.Root = None, *, cfg: Any = None, upstream: Optional[dict] = None) -> dict:
    """給狀態頁：{判斷點: {分組: {"model", "state": "ok"|"revoked"|"suspended"|"expired"|"error", "reasons": [...]}}}。"""
    return copy.deepcopy(_resolve(pinned, root, cfg, upstream)[2])


def clear_caches() -> None:
    """測試用：清掉這個程序裡的快取（上游、active.json、停用名單、模型組）。"""
    with _LOCK:
        _ACTIVE_CACHE.clear()
        _REVOKED_CACHE.clear()
        _MS_CACHE.clear()
        _UP_CACHE.clear()
        _DEFAULT_CFG.clear()
