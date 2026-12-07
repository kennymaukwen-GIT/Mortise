"""機器指紋：這台電腦上「會影響成績單數字」的東西。

為什麼要有：③的字型候選列的是這台機器的字型、⑤的斷行與框寬也用本機字型量、⑦用 LibreOffice 代替 PowerPoint 與 Word
渲染、文字辨識模型（onnxruntime）與 numpy 在不同的處理器、不同的數學函式庫上算出來的浮點數也不保證一樣。
所以兩份成績單只有在「同一台機器」上跑的才可以逐項比（scorecard compare 遇到指紋不同，結束碼 3）。

記下的東西（全部是規格與版本號，沒有主機名稱、使用者名稱、檔名或路徑）：
  - 作業系統種類、處理器架構、發行版或 macOS 版本、C 函式庫版本（glibc 的數學函式會影響浮點結果）
  - 處理器型號、核心數、Linux 上處理器指令集旗標的雜湊（虛擬機可能遮掉部分指令集，onnxruntime 與 OpenBLAS 依此選算法）
  - Python 版本、會影響數值的套件版本（numpy、scipy、onnxruntime、opencv 等）、numpy 用的 BLAS
  - LibreOffice 版本（沒有就記 None）
  - 本機字型清單的雜湊與字型數（只有雜湊：路徑與字型名稱都不寫進成績單）
沒有算進雜湊的：引擎版本裡已經有的東西（-ocr、-uv：換文字辨識模型是「引擎變了」，不是「機器變了」，
算進來會讓換模型的比較變成「不可比」）。成績單照規格在指紋旁邊另記 "ocr"、"uv" 兩欄（scorecard.run_scorecard 加的），
只供查看，不參與比對。作業系統核心版本也不記（容器重開就可能變，又不影響數值）。

hash 是 _HASHED 這些欄位的 SHA-256 前 12 碼；只要任何一項不同，就當成另一台機器。
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import subprocess
import sys
from importlib import metadata
from pathlib import Path
from typing import Any, Callable, Optional

FORMAT = "mortise.machine/1"

# 會影響數值的套件（名稱是 pip 的發行名稱；同一個套件有好幾種發行名稱時，依序找第一個裝了的）。
# 不放 pydantic、anthropic 這類不影響數字的套件：它們升級不該讓成績單變成「不可比」。
PACKAGES: dict[str, tuple[str, ...]] = {
    "numpy": ("numpy",),
    "scipy": ("scipy",),
    "onnxruntime": ("onnxruntime", "onnxruntime-silicon", "onnxruntime-gpu"),
    "opencv": ("opencv-python-headless", "opencv-python", "opencv-contrib-python-headless", "opencv-contrib-python"),
    "pillow": ("pillow",),
    "pypdfium2": ("pypdfium2",),
    "pikepdf": ("pikepdf",),
    "rapidocr": ("rapidocr",),
    "fonttools": ("fonttools",),
    "uharfbuzz": ("uharfbuzz",),
    "freetype-py": ("freetype-py",),
    "resvg-py": ("resvg-py",),
    "reportlab": ("reportlab",),
    "python-pptx": ("python-pptx",),
    "python-docx": ("python-docx",),
    "xlsxwriter": ("xlsxwriter",),
    "lxml": ("lxml",),
    "opencc": ("opencc-python-reimplemented",),
}

# 參與 hash 的欄位（"hash" 與 "format" 以外的全部）
_HASHED = ("system", "arch", "os", "libc", "cpu", "python", "packages", "blas", "libreoffice", "fonts")

_CACHE: dict[str, dict[str, Any]] = {}


def _digest(obj: Any, n: int = 12) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")).hexdigest()[:n]


def _os_release() -> Optional[str]:
    """發行版名稱與版本（Linux 讀 /etc/os-release；macOS 用 mac_ver）。"""
    if sys.platform == "darwin":
        v = platform.mac_ver()[0]
        return f"macOS {v}" if v else "macOS"
    if os.name == "nt":
        return f"Windows {platform.release()} {platform.version()}".strip()
    try:
        info = {}
        for line in Path("/etc/os-release").read_text(encoding="utf-8").splitlines():
            k, _, v = line.partition("=")
            info[k.strip()] = v.strip().strip('"')
        return info.get("PRETTY_NAME") or " ".join(x for x in (info.get("NAME"), info.get("VERSION_ID")) if x) or None
    except OSError:
        return None


def _libc() -> Optional[str]:
    if sys.platform == "darwin" or os.name == "nt":
        return None  # 系統內建，跟著作業系統版本走
    lib, ver = platform.libc_ver()
    return f"{lib} {ver}".strip() or None


def _cpu() -> dict[str, Any]:
    """處理器型號、核心數；Linux 另記指令集旗標的雜湊。"""
    model: Optional[str] = None
    flags: Optional[str] = None
    if sys.platform == "darwin":
        try:
            model = subprocess.run(["sysctl", "-n", "machdep.cpu.brand_string"], capture_output=True, text=True, timeout=5).stdout.strip() or None
        except (OSError, subprocess.SubprocessError):
            model = None
    else:
        try:
            for line in Path("/proc/cpuinfo").read_text(encoding="utf-8", errors="replace").splitlines():
                k, _, v = line.partition(":")
                k = k.strip()
                if model is None and k in ("model name", "Hardware", "cpu model"):
                    model = v.strip() or None
                elif flags is None and k in ("flags", "Features"):
                    flags = _digest(sorted(v.split()), 8)
        except OSError:
            pass
    if not model:
        model = platform.processor() or None
    return {"model": model, "cores": os.cpu_count(), "flags": flags}


def _packages() -> dict[str, Optional[str]]:
    out: dict[str, Optional[str]] = {}
    for key, names in PACKAGES.items():
        ver = None
        for n in names:
            try:
                ver = metadata.version(n)
                break
            except metadata.PackageNotFoundError:
                continue
        out[key] = ver
    return out


def _blas() -> Optional[str]:
    """numpy 用的 BLAS（OpenBLAS、Accelerate……）與版本：矩陣運算的浮點結果跟它有關。"""
    try:
        import numpy as np

        cfg = np.show_config(mode="dicts")
        blas = (cfg.get("Build Dependencies") or {}).get("blas") or {}
        name, ver = blas.get("name"), blas.get("version")
        return f"{name} {ver}".strip() if name else None
    except Exception:  # noqa: BLE001 —— 舊版 numpy 沒有 mode="dicts"
        return None


def _libreoffice() -> Optional[str]:
    """⑦驗證用的 LibreOffice 版本；沒有就是 None。沿用引擎的查法（同一個行程只啟動一次 soffice）。"""
    try:
        from ..engine import _verify_engine

        return _verify_engine()
    except Exception:  # noqa: BLE001
        return None


def _fonts() -> dict[str, Any]:
    """本機字型清單的指紋：每個字型的（檔名、集合裡第幾個、字族、樣式、粗細、斜度、檔案大小）排序後的雜湊。
    只留雜湊與數量：字型名稱與路徑不寫進成績單。用檔名而不用完整路徑：同一批字型放在別的資料夾，結果一樣。"""
    try:
        from ..tools.fontfind import list_fonts

        rows = []
        for e in list_fonts():
            try:
                size = os.stat(e.path).st_size
            except OSError:
                size = None
            rows.append([os.path.basename(e.path), int(e.index), sorted(e.families), e.style, int(e.weight), int(e.slant), size])
        rows.sort(key=lambda r: json.dumps(r, ensure_ascii=False, default=str))
        return {"count": len(rows), "hash": _digest(rows)}
    except Exception as e:  # noqa: BLE001
        return {"count": None, "hash": None, "error": type(e).__name__}


def fingerprint(refresh: bool = False, libreoffice: Optional[Callable[[], Optional[str]]] = None) -> dict[str, Any]:
    """這台機器的指紋（同一個行程只算一次；refresh=True 重算）。libreoffice 可傳入查版本的函式（測試用）。"""
    if not refresh and "fp" in _CACHE:
        return json.loads(json.dumps(_CACHE["fp"]))
    fp: dict[str, Any] = {
        "format": FORMAT,
        "system": platform.system() or None,
        "arch": platform.machine() or None,
        "os": _os_release(),
        "libc": _libc(),
        "cpu": _cpu(),
        "python": f"{platform.python_version()} ({platform.python_implementation()})",
        "packages": _packages(),
        "blas": _blas(),
        "libreoffice": (libreoffice or _libreoffice)(),
        "fonts": _fonts(),
    }
    fp["hash"] = fingerprint_hash(fp)
    _CACHE["fp"] = fp
    return json.loads(json.dumps(fp))


def fingerprint_hash(fp: dict[str, Any]) -> str:
    """指紋的雜湊（12 碼）：只看 _HASHED 這些欄位，所以讀回來的成績單也能重算、核對。"""
    return _digest({k: fp.get(k) for k in _HASHED})


_LABELS = {"system": "作業系統", "arch": "處理器架構", "os": "作業系統版本", "libc": "C 函式庫", "cpu": "處理器", "python": "Python",
           "packages": "套件版本", "blas": "numpy 的 BLAS", "libreoffice": "LibreOffice", "fonts": "本機字型清單",
           "ocr": "文字辨識模型", "uv": "攤平模型"}


def diff(a: Optional[dict[str, Any]], b: Optional[dict[str, Any]]) -> list[str]:
    """兩個指紋哪裡不同（給人看的中文，一項一句）。相同回空清單；任一邊沒有指紋回一句「沒有記機器指紋」。"""
    if not a or not b:
        which = "兩份" if not a and not b else ("舊" if not a else "新")
        return [f"{which}成績單沒有記機器指紋（較早的成績單），無法確認是同一台機器"]
    out = []
    for k in _HASHED:
        va, vb = a.get(k), b.get(k)
        if va == vb:
            continue
        if k == "packages" and isinstance(va, dict) and isinstance(vb, dict):
            for p in sorted(set(va) | set(vb)):
                if va.get(p) != vb.get(p):
                    out.append(f"套件 {p}：{va.get(p) or '沒有'} → {vb.get(p) or '沒有'}")
        elif k == "cpu" and isinstance(va, dict) and isinstance(vb, dict):
            for p, lab in (("model", "處理器型號"), ("cores", "核心數"), ("flags", "處理器指令集")):
                if va.get(p) != vb.get(p):
                    out.append(f"{lab}：{va.get(p)} → {vb.get(p)}")
        elif k == "fonts":
            ca = (va or {}).get("count") if isinstance(va, dict) else None
            cb = (vb or {}).get("count") if isinstance(vb, dict) else None
            out.append(f"本機字型清單不同（{ca} 個 → {cb} 個；只比雜湊，不列名稱）")
        else:
            out.append(f"{_LABELS.get(k, k)}：{va or '沒有'} → {vb or '沒有'}")
    if not out and fingerprint_hash(a) != fingerprint_hash(b):
        out.append("指紋的雜湊不同（欄位看起來一樣，可能是指紋格式不同）")
    return out


def summary(fp: Optional[dict[str, Any]]) -> str:
    """一行給人看的摘要（成績單 Markdown 的表頭用）。"""
    if not fp:
        return "沒有記"
    cpu = fp.get("cpu") or {}
    pk = fp.get("packages") or {}
    fonts = fp.get("fonts") or {}
    parts = [f"{fp.get('os') or fp.get('system') or '?'}（{fp.get('arch') or '?'}）",
             f"{cpu.get('model') or '處理器不明'}，{cpu.get('cores') or '?'} 核",
             f"Python {fp.get('python') or '?'}",
             f"numpy {pk.get('numpy') or '?'}、onnxruntime {pk.get('onnxruntime') or '?'}",
             fp.get("libreoffice") or "沒有 LibreOffice",
             f"字型 {fonts.get('count') if fonts.get('count') is not None else '?'} 個"]
    return "、".join(parts) + f"；指紋 `{fp.get('hash') or '?'}`"
