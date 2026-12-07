"""帳本（規格 2.4）：只增不改的學習紀錄，放在 <學習資料夾>/ledger/<種類>-YYYYMM.jsonl。

種類：decisions（每次判斷）、answers（每個答案）、shadow（影子模式的意見）、events（換上、退回、關卡、報告、通知…）、
health（所有工作的健康計數；由 health.py 合併寫入，這裡只負責讀與刪期）。

規矩：
- 每列一行 JSON（鍵排序、不轉義中文、沒有多餘空白：同樣內容的列位元組相同，補開同意時補抄的列才會與一開始就同意時相同）。
- 寫入一律在 ledger 鎖內；一次附加用一次 write()，附加前先確認檔尾是換行（上一個寫入者若死在半列，不會把新列一起弄壞）。
- 讀不拿鎖，壞列略過。
- 寫入前查墓碑：列裡有 "job" 而且這份工作有有效的墓碑 → 不寫（回 False）。查墓碑與寫入在同一次鎖內，
  所以「刪除」與「抄帳本」不論誰先誰後，刪掉的都不會被抄回來。
- 依種類用 schema.py 驗證：帳本類的列多一個鍵就拒收，字串欄位都有固定格式（不放文件上的字、檔名、原始字型名稱）。
- 只增不改，兩個例外（都在 ledger 鎖內，並在 events 記一列，事件裡只有加鹽的雜湊）：
  （1）forget_job()：刪除工作或撤回同意；（2）purge()：超過保存期限的月檔整個刪掉。改寫一律先寫暫存檔再改名。
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator, Optional

from . import groups, locks, paths, tombstones
from .schema import validate_ledger_row

KINDS = paths.LEDGER_KINDS  # ("decisions", "answers", "shadow", "events", "health")
# 這幾種的列帶工作 id，刪除工作時要改寫
JOB_KINDS = ("decisions", "answers", "shadow")

_ENC = json.JSONEncoder(ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def encode(row: dict) -> bytes:
    """一列的位元組（含結尾換行）。"""
    return (_ENC.encode(row) + "\n").encode("utf-8")


def _month_key(kind: str, row: dict) -> str:
    if kind == "health":
        d = str(row.get("date", ""))
        return d[:4] + d[5:7]
    return paths.month_of(str(row["t"]))


def _prepare(kind: str, row: dict) -> dict:
    if kind not in KINDS:
        raise ValueError(f"沒有這種帳本：{kind}")
    if not isinstance(row, dict):
        raise ValueError("帳本的一列要是 dict")
    if kind != "health" and "t" not in row:
        row = {**row, "t": paths.iso()}
    return validate_ledger_row(kind, row)


def _write_rows(path: Path, chunks: list[bytes]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        size = os.fstat(fd).st_size
        data = b"".join(chunks)
        if size and os.pread(fd, 1, size - 1) != b"\n":
            data = b"\n" + data
        view = memoryview(data)
        while view:  # 一般檔案的 write() 一次寫完；保險起見照樣迴圈
            n = os.write(fd, view)
            view = view[n:]
    finally:
        os.close(fd)


def append(kind: str, row: dict, root: paths.Root = None, *, wait_s: Optional[float] = 5.0) -> bool:
    """附加一列。row 有 "job" 而且這份工作有有效墓碑 → 不寫、回 False；寫了回 True。
    驗證不過 → ValueError；拿不到鎖（等 wait_s 秒；None 一直等）→ locks.LockBusy。
    health 不走這裡（要合併，請用 health.add）。"""
    if kind == "health":
        raise ValueError("健康計數要合併成「每天每格一列」，請用 mortise.learn.health.add()")
    clean = _prepare(kind, row)
    path = paths.ledger_file(kind, _month_key(kind, clean), root)
    with locks.hold("ledger", wait_s, root):
        job = clean.get("job")
        if isinstance(job, str) and tombstones.is_dead(job, root):
            return False
        _write_rows(path, [encode(clean)])
    return True


def append_many(kind: str, rows: list[dict], root: paths.Root = None, *, wait_s: Optional[float] = 5.0) -> int:
    """一次附加多列（同一次鎖內；依月份分檔）。有效墓碑的工作的列略過。回傳實際寫了幾列。
    任何一列驗證不過 → ValueError，一列都不寫。"""
    if kind == "health":
        raise ValueError("健康計數要合併成「每天每格一列」，請用 mortise.learn.health.add()")
    clean = [_prepare(kind, r) for r in rows]
    if not clean:
        return 0
    written = 0
    with locks.hold("ledger", wait_s, root):
        dead: dict[str, bool] = {}
        by_file: dict[Path, list[bytes]] = {}
        for r in clean:
            job = r.get("job")
            if isinstance(job, str):
                if job not in dead:
                    dead[job] = tombstones.is_dead(job, root)
                if dead[job]:
                    continue
            by_file.setdefault(paths.ledger_file(kind, _month_key(kind, r), root), []).append(encode(r))
            written += 1
        for path, chunks in sorted(by_file.items()):
            _write_rows(path, chunks)
    return written


def months(kind: str, root: paths.Root = None) -> list[str]:
    """這種帳本有哪些月份（"YYYYMM"，由舊到新）。"""
    if kind not in KINDS:
        raise ValueError(f"沒有這種帳本：{kind}")
    d = paths.ledger_dir(root)
    out = []
    for f in d.glob(f"{kind}-*.jsonl") if d.is_dir() else ():
        m = f.stem[len(kind) + 1:]
        if len(m) == 6 and m.isdigit():
            out.append(m)
    return sorted(out)


_all_months = months  # read() 的參數也叫 months，內部用這個名字


def _iter_file(path: Path) -> Iterator[dict]:
    try:
        fh = open(path, "rb")
    except FileNotFoundError:
        return
    with fh:
        for line in fh:
            if not line.endswith(b"\n"):  # 檔尾的半列（別人正在寫）：略過
                break
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if isinstance(obj, dict):
                yield obj


def read(kind: str, months: Optional[Iterable[str]] = None, root: paths.Root = None) -> Iterator[dict]:
    """依月份由舊到新讀出每一列（不拿鎖；壞列略過）。months=None 是全部月份。"""
    ms = sorted(months) if months is not None else _all_months(kind, root)
    for m in ms:
        yield from _iter_file(paths.ledger_file(kind, m, root))


def _rewrite_without(path: Path, job_id: str, extra: Iterable[str] = ()) -> int:
    """改寫一個月檔，拿掉這份工作的列（以及任何含這個工作 id 字樣、extra 裡任何字樣、或讀不懂的列）。回傳拿掉幾列。
    呼叫端拿著 ledger 鎖。"""
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return 0
    # 含這個工作 id 字樣的列也拿掉（例如某站把它寫進別的欄）；太短的字樣不做比對，免得誤刪別人的列
    needles = [n.encode("utf-8") for n in (job_id, *extra) if n and len(n) >= 12]
    kept: list[bytes] = []
    removed = 0
    for line in raw.splitlines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            removed += 1  # 壞列：讀的人本來就略過；改寫時一併清掉（它可能是這份工作寫到一半的列）
            continue
        if (isinstance(obj, dict) and obj.get("job") == job_id) or any(n in line for n in needles):
            removed += 1
            continue
        kept.append(line + b"\n")
    if removed:
        paths.atomic_write(path, b"".join(kept))
    return removed


def forget_job(job_id: str, doc_id: Optional[str], *, reason: str = "delete", root: paths.Root = None) -> dict[str, int]:
    """刪除工作或撤回「拿去學」（規格 2.4）：在回應使用者之前同步做完。一次拿 ledger 鎖（一直等）：
      (1) 把這份工作在 decisions、answers、shadow 各月檔與群組索引裡的列刪掉（暫存檔改名）；
          events 各月檔裡含這個工作 id 或 doc_id 前 16 碼字樣的列也刪掉（事件本來就不該有，萬一有站寫了也不留下）；
      (2) 寫墓碑；
      (3) 刪掉學習資料夾 runs/*/rerun/ 底下這份工作（以及任何已經有墓碑的工作）的暫存複本（rerun.sweep_copies）；
      (4) events 記一列 {"kind":"forget","job_hash":<加鹽>,"reason":…}（不寫工作 id）。
    墓碑放在刪列之後寫（審查 F2）：整段都在 ledger 鎖內，別的寫入者看不出先後；但如果程序死在中間，
    「沒有墓碑」等於「這次刪除沒發生」（工作資料夾與 job.json 都還在，使用者可以再刪一次），
    不會留下「有墓碑、帳本列卻還在、也沒有人會再來清」的狀態。任何一步失敗都丟例外，呼叫端要當作「刪除沒做完」。
    回傳各刪了幾列：{"decisions": n, "answers": n, "shadow": n, "groups": n}。花費帳本的工作 id 由呼叫端另外改成 "deleted"。"""
    if reason not in tombstones.REASONS:
        raise ValueError(f"原因只能是 {tombstones.REASONS}")
    from . import rerun  # 延後匯入：rerun 用到子程序與流水線，只有刪除時才需要它的清理函式

    doc16 = str(doc_id)[:16] if doc_id and len(str(doc_id)) >= 16 else None
    out: dict[str, int] = {}
    with locks.hold("ledger", None, root):
        for kind in JOB_KINDS:
            n = 0
            for m in months(kind, root):
                n += _rewrite_without(paths.ledger_file(kind, m, root), job_id)
            out[kind] = n
        out["groups"] = groups.forget(job_id, root)
        n_events = 0
        for m in months("events", root):
            n_events += _rewrite_without(paths.ledger_file("events", m, root), job_id, (doc16,) if doc16 else ())
        tombstones.add(job_id, doc_id, reason, root)
        n_copies = rerun.sweep_copies(root)
        ev = {"t": paths.iso(), "kind": "forget", "job_hash": paths.salted(job_id, root), "reason": reason,
              "removed": sum(out.values()), "events": n_events, "copies": n_copies}
        try:
            _write_rows(paths.ledger_file("events", paths.month_of(), root), [encode(validate_ledger_row("events", ev))])
        except OSError:
            pass  # 這一列只是紀錄；墓碑與刪列都做完了，磁碟滿寫不進這一列不算刪除失敗
    return out


def _month_end(m: str) -> datetime:
    y, mo = int(m[:4]), int(m[4:])
    first_next = datetime(y + (mo == 12), 1 if mo == 12 else mo + 1, 1, tzinfo=timezone.utc)
    return first_next


def purge(keep_days: int, root: paths.Root = None, *, now: Optional[datetime] = None) -> list[str]:
    """刪掉整個月都超過保存期限的月檔（規格 2.4 的第二個例外；預設 365 天，learn.toml 的 ledger.keep_days）。
    在 ledger 鎖內做，並在 events 記一列。回傳刪掉的檔名（例如 "decisions-202412.jsonl"）。"""
    now = now or paths.utcnow()
    cutoff = now - timedelta(days=keep_days)
    removed: list[str] = []
    with locks.hold("ledger", None, root):
        for kind in KINDS:
            for m in months(kind, root):
                if _month_end(m) <= cutoff:
                    f = paths.ledger_file(kind, m, root)
                    try:
                        f.unlink()
                        removed.append(f.name)
                    except FileNotFoundError:
                        pass
        if removed:
            ev = {"t": paths.iso(now), "kind": "purge", "files": len(removed), "keep_days": int(keep_days),
                  "months": sorted({n.rsplit("-", 1)[1][:6] for n in removed})}
            _write_rows(paths.ledger_file("events", paths.month_of(now), root), [encode(validate_ledger_row("events", ev))])
    return removed


# ---------------------------------------------------------------- 追蹤 → 判斷列（觀察員與補抄共用，保證兩條路寫出的列相同）


def decision_from_trace(trace_row: dict, header: dict, *, job: str, doc_id: str, cgroup: str, t: Optional[str] = None) -> dict:
    """把一列追蹤（type="decision"）加上表頭，轉成規格 2.4 的判斷列（還沒寫進帳本；交給 append／append_many 時再驗一次）。
    doc 是 doc_id 前 16 碼；key 是表頭快取鍵的前 12 碼；ai、engine 來自表頭。追蹤裡的 user 欄不抄（final 已經是答案的編號）。"""
    if trace_row.get("type") != "decision":
        raise ValueError("只有 type=decision 的追蹤列可以轉成判斷列")
    model = trace_row.get("model")
    row: dict[str, Any] = {
        "v": 2, "t": t or paths.iso(), "job": job, "doc": str(doc_id)[:16], "cgroup": cgroup,
        "page": trace_row.get("page") if trace_row.get("page") is not None else 0,
        "group": trace_row["group"], "slot": trace_row["slot"], "schema": trace_row.get("schema"), "unit": trace_row["unit"],
        "rows": trace_row.get("rows") or [], "candidates": trace_row.get("candidates") or [],
        "rule": trace_row["rule"],
        "model": None if model is None else {"id": model.get("id"), "choice": model.get("choice"), "conf": model.get("conf")},
        "ood": bool(trace_row.get("ood")), "final": trace_row["final"], "by": trace_row["by"],
        "ai": bool(header.get("ai")), "engine": header["engine"], "key": str(header["key"])[:12],
        "error": trace_row.get("error"),
    }
    return row
