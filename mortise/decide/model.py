"""模型包（mortise.model/2）：載入檢查、numpy 推論、「沒看過的輸入」保護（規格 2.5）。

模型包是一個 JSON 檔，不用 pickle：可攜、可以安全載入（JSON 不會執行程式）、看得懂、推論不需要訓練用的套件。
這裡只相依 numpy 與標準函式庫；伺服器程序永遠不 import scikit-learn。

推論的定義（訓練站匯出、評測站重放都以這裡為準，不要自己重寫；離線重放一律呼叫 runtime.evaluate()）：
  1. 特徵列先經 slots.vectorize() 變成數值向量（欄位順序＝pack["features"]＝slots.columns()）。
  2. 原始分數 raw：
     - logreg：raw = Σ ((x − mean) ÷ scale) × coef ＋ intercept
     - gbdt：raw = init ＋ learning_rate × Σ 每棵樹的葉值；比較前特徵先轉成 float32，規則是「x <= threshold 往左」
       （與 scikit-learn 的樹一致）；樹用平的陣列表示，left、right 是節點編號，葉節點的 feature 是 -1。
  3. 校正（calibration）：{"type": "platt", "a": a, "b": b} 表示 z = a × raw ＋ b；{"type": "none"} 或 null 表示 z = raw。
  4. binary（是／否，一列）：p = sigmoid(z)；選 1（"true"）當且僅當 p > 0.5；把握度 = max(p, 1 − p)。
     choose（每個候選一列）：每列各得一個 z，經 softmax 得到機率；選機率最大的（同分取前面的）；
     把握度 = 第一名機率 − 第二名機率（候選只有一個時為 1）。choose 的 b 在 softmax 裡互相抵銷，等於只有溫度 a。
  5. 範圍保護：模型包記著每一欄在訓練資料裡的第 1 與第 99 百分位 [lo, hi]；
     任何一欄超出 [lo − 0.1 ×（hi − lo）, hi ＋ 0.1 ×（hi − lo）] → 「沒看過的輸入」（ood），改用規則（模型的意見照樣記）。
     choose 型的每一列（每個候選）都要檢查。
"""

from __future__ import annotations

import hashlib
import json
import math
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

import numpy as np

from .slots import SLOTS, columns

FORMAT = "mortise.model/2"
ACTIVE_FORMAT = "mortise.active/2"
MAX_BYTES = 2 * 1024 * 1024
MAX_TREES = 1000
MAX_DEPTH = 16
RANGE_MARGIN = 0.1  # 寫死在框架（所有判斷點相同）；模型包的 ranges.margin 必須等於它
ALGOS = ("logreg", "gbdt")
ACTIVE_STATES = (None, "watch", "live")  # 模型清單裡這幾種狀態的項才會用；"suspended"（暫停）一律略過

ErrorFn = Callable[[str, str, str], None]


class ModelLoadError(Exception):
    """模型包不能用。code 是固定代碼（給事件與健康計數用）：
    "format"、"sha256"、"slot"、"schema"、"features"、"ranges"、"size"、"trees"、"depth"、"node_order"、"not_finite"、"io"。"""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.code = code


class InferenceError(Exception):
    """推論時發現的問題（例如輸出不是有限值、列數不對）。runtime.evaluate() 會接住，回到規則。"""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


# ---------------------------------------------------------------- 雜湊與數值檢查


def pack_sha256(pack: dict) -> str:
    """拿掉 "id"、"sha256" 兩欄後，鍵排序的 JSON（separators=(",", ":")、不轉義非 ASCII）的 SHA-256（64 碼）。
    含非有限值（NaN、無限大）的模型包沒有雜湊：丟 ValueError。"""
    body = {k: v for k, v in pack.items() if k not in ("id", "sha256")}
    text = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def model_id(slot: str, sha256: str) -> str:
    """模型 id：<判斷點>@<sha256 前 8 碼>。內容相同，id 就相同。"""
    return f"{slot}@{sha256[:8]}"


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _all_finite(obj: Any) -> bool:
    if isinstance(obj, float):
        return math.isfinite(obj)
    if isinstance(obj, int) and not isinstance(obj, bool):
        try:
            float(obj)  # 大到轉不成浮點數的整數（例如 10**400）也算「不是有限值」
        except OverflowError:
            return False
        return True
    if isinstance(obj, dict):
        return all(_all_finite(v) for v in obj.values())
    if isinstance(obj, (list, tuple)):
        return all(_all_finite(v) for v in obj)
    return True


def _nums(v: Any, n: Optional[int] = None) -> bool:
    return isinstance(v, list) and (n is None or len(v) == n) and all(_is_num(x) for x in v)


# ---------------------------------------------------------------- 載入檢查

_PACK_CACHE: dict[tuple[str, int, int], dict] = {}
_CACHE_LOCK = threading.Lock()

# 檢查壞模型包時可能冒出來的其他例外（太深的巢狀、轉不成浮點數的數、型別不對…）：一律當成「格式不對」，
# 不讓它漏出去拖垮整份模型清單（規格 2.5：任何一項檢查不過 → 回到規則並記事件）。
_BAD_PACK_ERRORS = (RecursionError, OverflowError, TypeError, ValueError, KeyError, IndexError, AttributeError)


def load_pack(source: Path | str | dict) -> dict:
    """規格 2.5 的全部載入檢查；任何一項不過 → ModelLoadError（帶代碼）。通過時回傳模型包內容（請當成唯讀）。
    除了 ModelLoadError 不會丟別的例外（壞掉的內容一律是代碼 "format"）。
    給檔案路徑時依（路徑、大小、修改時間）快取：模型倉庫裡的檔寫入後不再修改。"""
    if isinstance(source, dict):
        try:
            size = len(json.dumps(source, ensure_ascii=False).encode("utf-8"))
        except _BAD_PACK_ERRORS as e:
            raise ModelLoadError("format", f"模型包不是 JSON：{type(e).__name__}") from None
        if size > MAX_BYTES:
            raise ModelLoadError("size", f"模型包超過 {MAX_BYTES} 位元組")
        _check_safely(source)
        return source
    path = Path(source)
    try:
        st = path.stat()
    except OSError as e:
        raise ModelLoadError("io", f"讀不到模型包：{type(e).__name__}") from None
    if st.st_size > MAX_BYTES:
        raise ModelLoadError("size", f"模型包超過 {MAX_BYTES} 位元組")
    key = (str(path.resolve()), st.st_size, st.st_mtime_ns)
    with _CACHE_LOCK:
        hit = _PACK_CACHE.get(key)
    if hit is not None:
        return hit
    try:
        pack = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as e:
        raise ModelLoadError("io", f"讀不到模型包：{type(e).__name__}") from None
    except RecursionError:
        raise ModelLoadError("format", "模型包的巢狀太深") from None
    _check_safely(pack)
    with _CACHE_LOCK:
        if len(_PACK_CACHE) > 256:
            _PACK_CACHE.clear()
        _PACK_CACHE[key] = pack
    return pack


def _check_safely(pack: Any) -> None:
    """_check()，但其他例外（太深、太大的數…）一律換成 ModelLoadError("format")。"""
    try:
        _check(pack)
    except ModelLoadError:
        raise
    except _BAD_PACK_ERRORS as e:
        raise ModelLoadError("format", f"模型包的內容不對：{type(e).__name__}") from None


def _check(pack: Any) -> None:
    if not isinstance(pack, dict) or pack.get("format") != FORMAT:
        raise ModelLoadError("format", "不認得的模型包格式")
    if not _all_finite(pack):
        raise ModelLoadError("not_finite", "模型包裡有不是有限值的數")
    sha = pack.get("sha256")
    try:
        want = pack_sha256(pack)
    except (TypeError, ValueError):
        raise ModelLoadError("format", "模型包算不出雜湊") from None
    if not isinstance(sha, str) or sha != want:
        raise ModelLoadError("sha256", "模型包的雜湊不符")
    slot_name = pack.get("slot")
    slot = SLOTS.get(slot_name) if isinstance(slot_name, str) else None
    if slot is None or pack.get("kind") != slot.kind:
        raise ModelLoadError("slot", "模型包的判斷點不存在或種類不符")
    if pack.get("id") != model_id(slot.name, sha):
        raise ModelLoadError("sha256", "模型包的 id 與雜湊不符")
    if pack.get("schema") != slot.schema:
        raise ModelLoadError("schema", "模型包的特徵表版本與程式不同")
    cols = list(columns(slot.name))
    if pack.get("features") != cols:
        raise ModelLoadError("features", "模型包的特徵欄位與程式的登記表不同")
    n = len(cols)
    rg = pack.get("ranges")
    if (not isinstance(rg, dict) or not _nums(rg.get("lo"), n) or not _nums(rg.get("hi"), n)
            or any(a > b for a, b in zip(rg["lo"], rg["hi"])) or rg.get("margin", RANGE_MARGIN) != RANGE_MARGIN):
        raise ModelLoadError("ranges", "模型包的特徵範圍長度不對、上下顛倒，或邊界不是 0.1")
    algo = pack.get("algo")
    if algo not in ALGOS:
        raise ModelLoadError("format", "不認得的演算法")
    if algo == "logreg":
        lr = pack.get("logreg")
        if (not isinstance(lr, dict) or not _nums(lr.get("mean"), n) or not _nums(lr.get("scale"), n)
                or not _nums(lr.get("coef"), n) or not _is_num(lr.get("intercept")) or any(s == 0 for s in lr["scale"])):
            raise ModelLoadError("format", "邏輯迴歸的參數不完整")
    else:
        _check_gbdt(pack.get("gbdt"), n)
    cal = pack.get("calibration")
    if cal is not None and not (isinstance(cal, dict) and (cal.get("type") == "none"
                                                         or (cal.get("type") == "platt" and _is_num(cal.get("a")) and _is_num(cal.get("b"))))):
        raise ModelLoadError("format", "不認得的校正方式")
    tau = pack.get("tau")
    if not _is_num(tau) or not 0.0 <= float(tau) <= 1.0:
        raise ModelLoadError("format", "門檻 tau 必須介於 0 與 1")


def _check_gbdt(g: Any, n: int) -> None:
    if not isinstance(g, dict) or not _is_num(g.get("init")) or not _is_num(g.get("learning_rate")) or not isinstance(g.get("trees"), list):
        raise ModelLoadError("format", "梯度提升樹的參數不完整")
    trees = g["trees"]
    if len(trees) > MAX_TREES:
        raise ModelLoadError("trees", f"樹超過 {MAX_TREES} 棵")
    for t in trees:
        if not isinstance(t, dict):
            raise ModelLoadError("format", "樹的格式不對")
        feat, thr, left, right, val = (t.get(k) for k in ("feature", "threshold", "left", "right", "value"))
        m = len(feat) if isinstance(feat, list) else 0
        if m == 0 or not all(_nums(a, m) for a in (feat, thr, left, right, val)):
            raise ModelLoadError("format", "樹的陣列長度不一致")
        if not all(isinstance(f, int) and -1 <= f < n for f in feat):
            raise ModelLoadError("format", "樹的特徵編號超出範圍")
        depth = [0] * m
        for i in range(m):
            if feat[i] < 0:
                continue
            for child in (left[i], right[i]):
                if not isinstance(child, int) or not i < child < m:
                    raise ModelLoadError("node_order", "子節點的編號必須大於父節點")
                depth[child] = max(depth[child], depth[i] + 1)
        if max(depth) > MAX_DEPTH:
            raise ModelLoadError("depth", f"樹的深度超過 {MAX_DEPTH}")


# ---------------------------------------------------------------- 編譯（numpy 陣列）與推論


@dataclass(frozen=True, eq=False)
class _Compiled:
    kind: str
    lo: np.ndarray
    hi: np.ndarray
    algo: str
    mean: Optional[np.ndarray] = None
    scale: Optional[np.ndarray] = None
    coef: Optional[np.ndarray] = None
    intercept: float = 0.0
    init: float = 0.0
    rate: float = 0.0
    roots: Optional[np.ndarray] = None
    feat: Optional[np.ndarray] = None
    thr: Optional[np.ndarray] = None
    left: Optional[np.ndarray] = None
    right: Optional[np.ndarray] = None
    value: Optional[np.ndarray] = None
    cal_a: float = 1.0
    cal_b: float = 0.0


def _compile(pack: dict) -> _Compiled:
    lo = np.asarray(pack["ranges"]["lo"], dtype=np.float64)
    hi = np.asarray(pack["ranges"]["hi"], dtype=np.float64)
    span = hi - lo
    cal = pack.get("calibration") or {}
    a, b = (float(cal["a"]), float(cal["b"])) if cal.get("type") == "platt" else (1.0, 0.0)
    common = dict(kind=pack["kind"], lo=lo - RANGE_MARGIN * span, hi=hi + RANGE_MARGIN * span, algo=pack["algo"], cal_a=a, cal_b=b)
    if pack["algo"] == "logreg":
        lr = pack["logreg"]
        return _Compiled(mean=np.asarray(lr["mean"], np.float64), scale=np.asarray(lr["scale"], np.float64),
                         coef=np.asarray(lr["coef"], np.float64), intercept=float(lr["intercept"]), **common)
    g = pack["gbdt"]
    feats, thrs, lefts, rights, vals, roots = [], [], [], [], [], []
    off = 0
    for t in g["trees"]:
        m = len(t["feature"])
        roots.append(off)
        feats += t["feature"]
        thrs += t["threshold"]
        lefts += [off + int(x) for x in t["left"]]
        rights += [off + int(x) for x in t["right"]]
        vals += t["value"]
        off += m
    return _Compiled(init=float(g["init"]), rate=float(g["learning_rate"]), roots=np.asarray(roots, np.int64),
                     feat=np.asarray(feats, np.int64), thr=np.asarray(thrs, np.float64), left=np.asarray(lefts, np.int64),
                     right=np.asarray(rights, np.int64), value=np.asarray(vals, np.float64), **common)


def _raw(c: _Compiled, X: np.ndarray) -> np.ndarray:
    if c.algo == "logreg":
        return ((X - c.mean) / c.scale) @ c.coef + c.intercept
    out = np.full(X.shape[0], c.init, dtype=np.float64)
    if c.roots is None or c.roots.size == 0:
        return out
    X32 = X.astype(np.float32).astype(np.float64)  # 與 scikit-learn 的樹一樣：特徵以 float32 比較
    for i in range(X.shape[0]):
        idx = c.roots.copy()
        for _ in range(MAX_DEPTH + 1):
            f = c.feat[idx]
            internal = f >= 0
            if not internal.any():
                break
            x = X32[i, np.where(internal, f, 0)]
            nxt = np.where(x <= c.thr[idx], c.left[idx], c.right[idx])
            idx = np.where(internal, nxt, idx)
        else:
            raise InferenceError("node_order")  # 走了 MAX_DEPTH + 1 步還沒到葉節點（載入檢查不該讓這種樹進來）
        out[i] += c.rate * float(c.value[idx].sum())
    return out


def out_of_range(c: _Compiled, X: np.ndarray) -> bool:
    """任何一列的任何一欄超出（含 0.1 倍邊界的）訓練範圍。"""
    return bool(np.any(X < c.lo) or np.any(X > c.hi))


def infer(c: _Compiled, X: np.ndarray) -> tuple[int, float, list[float]]:
    """（選擇, 把握度, 每個選項的機率）。binary 的機率是 [p(false), p(true)]。
    算出非有限值時丟 InferenceError("not_finite")；numpy 的溢位、無效值警告一律不噴（由這裡的檢查接住）。"""
    with np.errstate(all="ignore"):
        return _infer(c, X)


def _infer(c: _Compiled, X: np.ndarray) -> tuple[int, float, list[float]]:
    z = c.cal_a * _raw(c, X) + c.cal_b
    if not np.all(np.isfinite(z)):
        raise InferenceError("not_finite")
    if c.kind == "binary":
        if z.shape[0] != 1:
            raise InferenceError("shape")
        p = float(1.0 / (1.0 + np.exp(-np.clip(z[0], -700.0, 700.0))))
        return (1 if p > 0.5 else 0), max(p, 1.0 - p), [1.0 - p, p]
    if z.shape[0] == 0:
        raise InferenceError("shape")
    e = np.exp(z - z.max())
    probs = e / e.sum()
    if not np.all(np.isfinite(probs)):
        raise InferenceError("not_finite")
    choice = int(np.argmax(probs))
    top = np.sort(probs)[::-1]
    conf = 1.0 if probs.size == 1 else float(top[0] - top[1])
    return choice, conf, [float(v) for v in probs]


# ---------------------------------------------------------------- 生效的模型與模型組


@dataclass(frozen=True, eq=False)
class ActiveModel:
    """一個在某個輸入分組生效的模型（已通過載入檢查）。"""

    slot: str
    group: str
    id: str  # "<判斷點>@<sha256 前 8 碼>"
    sha256: str
    tau: float
    pack: dict  # 已通過 load_pack 的內容（唯讀）
    compiled: Any = field(default=None, repr=False, compare=False)


def active_model(pack: dict, group: str, tau: Optional[float] = None) -> ActiveModel:
    """把通過檢查的模型包變成「在 group 生效」的模型；tau 預設用模型包裡的 tau（active.json 可以另外指定）。"""
    pack = load_pack(pack)
    raw = pack["tau"] if tau is None else tau
    if not _is_num(raw):  # 清單或釘選裡的 tau 是字串、清單、布林… → 這一項不能用（不是整份清單出錯）
        raise ModelLoadError("format", "門檻 tau 必須是數字")
    try:
        t = float(raw)
        compiled = _compile(pack)
    except _BAD_PACK_ERRORS as e:
        raise ModelLoadError("format", f"模型包的數值不對：{type(e).__name__}") from None
    if not math.isfinite(t) or not 0.0 <= t <= 1.0:
        raise ModelLoadError("format", "門檻 tau 必須介於 0 與 1")
    return ActiveModel(slot=pack["slot"], group=str(group), id=pack["id"], sha256=pack["sha256"], tau=t, pack=pack, compiled=compiled)


@dataclass(frozen=True)
class ModelSet:
    """一次執行用的模型組（每個「判斷點 × 輸入分組」最多一個模型）。空的模型組等於只用規則。"""

    models: tuple[ActiveModel, ...] = ()

    def get(self, slot: str, group: str) -> Optional[ActiveModel]:
        for m in self.models:
            if m.slot == slot and m.group == group:
                return m
        return None

    def entries(self) -> list[tuple[str, str, str, str, float]]:
        """（判斷點, 分組, 模型 id, sha256, tau），排序。"""
        return sorted((m.slot, m.group, m.id, m.sha256, float(m.tau)) for m in self.models)

    def __bool__(self) -> bool:
        return bool(self.models)


EMPTY_MODELS = ModelSet()


def fingerprint(ms: Optional[ModelSet], stage: Optional[int] = None, groups: Optional[Iterable[str]] = None) -> str:
    """判斷指紋：只取所屬階段等於 stage、分組在 groups 裡的項；沒有任何項 → ""（快取鍵、版本字串因此一個位元都不變）。
    否則是 sha256(json.dumps(排序後的 [[判斷點, 分組, sha256, tau], ...], separators=(",", ":"))) 的前 16 碼。"""
    if not ms:
        return ""
    want = None if groups is None else set(groups)
    items = []
    for m in ms.models:
        if stage is not None and (m.slot not in SLOTS or SLOTS[m.slot].stage != stage):
            continue
        if want is not None and m.group not in want:
            continue
        items.append([m.slot, m.group, m.sha256, float(m.tau)])
    if not items:
        return ""
    return hashlib.sha256(json.dumps(sorted(items), separators=(",", ":")).encode("utf-8")).hexdigest()[:16]


def _stderr_error(slot: str, group: str, code: str) -> None:
    print(f"模型清單：{slot}／{group} 的模型不能用（{code}），這一格改用規則。", file=sys.stderr)


def _entry_model(slot: str, group: str, entry: dict, file: Path) -> ActiveModel:
    pack = load_pack(file)
    if pack["slot"] != slot:
        raise ModelLoadError("slot", "模型包的判斷點與清單不符")
    if entry.get("model") and entry["model"] != pack["id"]:
        raise ModelLoadError("sha256", "清單裡的模型 id 與模型包不符")
    if entry.get("sha256") and entry["sha256"] != pack["sha256"]:
        raise ModelLoadError("sha256", "清單裡的雜湊與模型包不符")
    return active_model(pack, group, entry.get("tau"))


def load_models_file(path: str | Path | None, *, on_error: Optional[ErrorFn] = None) -> ModelSet:
    """給 --models、MORTISE_MODELS、成績單用：None、""、"none" → 空的模型組。
    檔案是 active.json 格式（mortise.active/2）。每一項的 model.json：項目裡有 "path" 就用它（相對於這個檔所在的資料夾），
    沒有就用 <這個檔所在資料夾>/../models/<判斷點>/<模型 id>/model.json（也就是放在學習資料夾 registry/ 底下時的位置）。
    狀態是 "suspended"（暫停）的項略過；項目裡的 sha256 與檔案不符、或載入檢查不過 → 略過那一項並呼叫 on_error(判斷點, 分組, 代碼)
    （沒給 on_error 就印到 stderr）。不做過期檢查（過期只在伺服器判斷）。清單檔本身讀不到或格式不對 → ValueError。"""
    if path is None or str(path).strip().lower() in ("", "none"):
        return EMPTY_MODELS
    report = on_error or _stderr_error
    p = Path(path).expanduser()
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as e:
        raise ValueError(f"讀不到模型清單 {p.name}：{type(e).__name__}") from None
    if not isinstance(data, dict) or data.get("format") != ACTIVE_FORMAT or not isinstance(data.get("slots") or {}, dict):
        raise ValueError(f"模型清單 {p.name} 不是 {ACTIVE_FORMAT} 格式")
    out: list[ActiveModel] = []
    for slot, by_group in sorted((data.get("slots") or {}).items()):
        if not isinstance(by_group, dict):
            continue
        for group, entry in sorted(by_group.items()):
            if not isinstance(entry, dict) or entry.get("state") not in ACTIVE_STATES:
                continue
            try:
                rel = entry.get("path")
                file = (p.parent / str(rel)) if rel else (p.parent.parent / "models" / slot / str(entry.get("model")) / "model.json")
                out.append(_entry_model(slot, group, entry, file))
            except ModelLoadError as e:
                report(slot, group, e.code)
            except Exception:  # noqa: BLE001  一項壞掉絕不能拖垮整份清單：略過這一項、照樣記事件
                report(slot, group, "format")
    return ModelSet(tuple(out))


def model_set_from_pins(pins: Optional[dict], models_root: Path, *, skip: Optional[Callable[[str, str, str], bool]] = None,
                        on_error: Optional[ErrorFn] = None) -> ModelSet:
    """pins 是 job.json 的 "models" 格式：{判斷點: {分組: {"model": id, "sha256": …, "tau": …}}}；
    model.json 在 <models_root>/<判斷點>/<模型 id>/model.json。skip(判斷點, 分組, 模型 id) 為真的不載入
    （學習系統用它濾掉停用、暫停、過期）。載入檢查不過 → 略過並呼叫 on_error。"""
    report = on_error or _stderr_error
    out: list[ActiveModel] = []
    if not isinstance(pins, dict):  # job.json 被手改成別的型別：等於沒有釘任何模型
        return EMPTY_MODELS
    for slot, by_group in sorted(pins.items()):
        if not isinstance(by_group, dict):
            continue
        for group, entry in sorted(by_group.items()):
            if not isinstance(entry, dict) or not entry.get("model"):
                continue
            mid = str(entry["model"])
            if skip is not None and skip(slot, group, mid):
                continue
            try:
                out.append(_entry_model(slot, group, entry, Path(models_root) / slot / mid / "model.json"))
            except ModelLoadError as e:
                report(slot, group, e.code)
            except Exception:  # noqa: BLE001  一項壞掉絕不能拖垮整組：略過這一項、照樣記事件
                report(slot, group, "format")
    return ModelSet(tuple(out))

