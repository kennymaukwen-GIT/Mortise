"""追蹤旁檔（mortise.trace/2，規格 2.3）：<工作資料夾>/decisions/<產物名>.jsonl。

第一列是表頭：{"format":"mortise.trace/2","artifact":"styled","key":"<這個產物的快取鍵>","engine":"<引擎版本>",
"models":"<⑤的判斷指紋或空字串>","ai":<這次流水線有沒有用 Claude>,"groups":{"0":"screenshot"}}；
之後每列一筆 decision 或 note（格式見 runtime.Collector.rows()）。

- 每份工作都寫，不論拿不拿去學：它留在工作資料夾裡，跟文件本身同一個隱私範圍、同一個 30 天期限。
- 寫入順序：先寫旁檔（暫存檔再改名），再存產物。中途當掉的話，產物的清單還沒更新，下次會重算並蓋掉旁檔。
- 命中快取時不重寫，旁檔沿用；讀的人用表頭的 key 核對旁檔與產物是同一次計算。
- 裡面只有數字、編號與本機字型庫的字型名稱，沒有文件上的字、檔名或檔案裡的原始字型名稱。

這個模組只相依標準函式庫（引擎不 import 學習系統；也不 import 流水線，避免循環匯入）。
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Optional

FORMAT = "mortise.trace/2"
ARTIFACT_OF_STAGE: dict[int, str] = {5: "styled", 7: "fidelity"}
DIR = "decisions"


def path(job_dir: Path, artifact: str) -> Path:
    """<工作>/decisions/<artifact>.jsonl"""
    return Path(job_dir) / DIR / f"{artifact}.jsonl"


def header(artifact: str, key: str, engine: str, models: str, ai: bool, groups: dict[int, str]) -> dict:
    return {"format": FORMAT, "artifact": artifact, "key": key, "engine": engine, "models": models or "", "ai": bool(ai),
            "groups": {str(k): v for k, v in sorted(groups.items())}}


# 共用編碼器（每列新建一個很慢）。本體列不逐一排序鍵：收集器產生的每個 dict 本來就依字母順序放（runtime.Collector.rows），
# 這樣一頁上千列省下約四分之一的寫檔時間；表頭照樣排序。
_SORTED = json.JSONEncoder(ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
_AS_IS = json.JSONEncoder(ensure_ascii=False, sort_keys=False, separators=(",", ":"), allow_nan=False)


def _row_encoder():
    """本體列的編碼器：結果與 _AS_IS.encode() 逐字相同，但只建一次 C 編碼器、不查循環參照
    （收集器產生的列不會有循環）。一頁上千列省下約一成多的寫檔時間（審查 F4）。沒有 C 加速時退回 _AS_IS.encode。"""
    try:
        from json.encoder import c_make_encoder, encode_basestring

        if c_make_encoder is None:
            raise ImportError
        enc = c_make_encoder(None, _AS_IS.default, encode_basestring, None, ":", ",", False, False, False)
        return lambda o: "".join(enc(o, 0))
    except Exception:  # noqa: BLE001  其他 Python 版本的簽名不同：用標準的編碼器
        return _AS_IS.encode


_ROW = _row_encoder()


def write(job_dir: Path, artifact: str, head: dict, rows: list[dict]) -> Path:
    """先寫暫存檔再改名（同一個資料夾裡，改名是原子的）。每列一個 JSON。"""
    target = path(job_dir, artifact)
    target.parent.mkdir(parents=True, exist_ok=True)
    text = "\n".join([_SORTED.encode(head), *(_ROW(o) for o in rows)]) + "\n"
    fd, tmp = tempfile.mkstemp(prefix=f".{artifact}.", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return target


def read(job_dir: Path, artifact: str) -> tuple[Optional[dict], list[dict]]:
    """（表頭, 本體列）；檔案不在 → (None, [])；壞列略過；第一列不是追蹤表頭 → (None, [])。"""
    try:
        lines = path(job_dir, artifact).read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return None, []
    out: list[dict] = []
    for ln in lines:
        try:
            obj = json.loads(ln)
        except ValueError:
            continue
        if isinstance(obj, dict):
            out.append(obj)
    if not out or out[0].get("format") != FORMAT:
        return None, []
    return out[0], out[1:]
