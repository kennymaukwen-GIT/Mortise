"""內容群組（規格 3.2）：把「同一份內容換個檔」歸成同一群，教材按群組分折，考題才不會漏進訓練。

為什麼要有：doc_id 是上傳檔案位元組的 SHA-256；同一張投影片截兩次圖、同一份簡報的 PDF 與截圖、重新匯出一次的檔，
doc_id 都不同。用 doc_id 分折，同一份內容會同時出現在訓練與考卷兩邊。

做法（收集站抄帳本時呼叫 assign()；只在本機算、只存雜湊）：
- 每一頁算感知雜湊：②工作影像縮成 9×8 灰階的 dHash，64 位元（page_dhash）。
- 每份文件算文字指紋：③文字的 5 字片段，64 組加鹽雜湊的 MinHash（text_minhash）。
- 任何一頁的 dHash 漢明距離 ≤ 6，或文字指紋估出的 Jaccard ≥ 0.8 → 同一群（聯集尋找，讀的時候算）。
  同一個 doc_id 或同一份工作的列也一定同群。群組 id 是群裡最早那份文件的加鹽 doc 值。

索引檔 <學習資料夾>/groups/index.jsonl，每列 {"v":1,"t","job":<加鹽>,"doc":<加鹽>,"dh":[…],"mh":[…]}：
- dh 存的是 dHash 與「由鹽導出的 64 位元遮罩」做 XOR 的值：兩頁的漢明距離不變，但沒有鹽就拿不回原本的縮圖明暗。
- mh 是加鹽雜湊的最小值，推不回文字。
- 寫入在 ledger 鎖內（與帳本、墓碑同一把），寫之前查墓碑。

兩個保守的地方（規格沒寫、合約記為 contract_requests）：
- 太素的頁（空白頁、只有一行字的標題頁）縮成 9×8 後幾乎沒有明暗差，任兩頁的 dHash 都很像，會把不相干的文件併成一群；
  這種頁 page_dhash() 回 None，不拿來比對。
- 字太少（去掉空白後不到 8 個不同的 5 字片段，大約 12 個字）的文件，文字指紋回 []，不拿來比對：
  「謝謝」「Q&A」這種字到處都有，拿來比會把不相干的文件併在一起。
這兩種文件仍然可以靠另一種指紋、或同一個 doc_id 歸群；兩種都沒有的，自己一群。
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import threading
import unicodedata
from pathlib import Path
from typing import Any, Iterable, Optional

import numpy as np

from . import locks, paths, tombstones
from .schema import GroupIndexRow

DHASH_W, DHASH_H = 9, 8
HAMMING_MAX = 6  # 規格 3.2
NUM_PERM = 64  # 規格 3.2：64 組加鹽雜湊
SHINGLE = 5  # 規格 3.2：5 字片段
JACCARD_MIN = 0.8  # 規格 3.2
MIN_MATCH = math.ceil(JACCARD_MIN * NUM_PERM)  # 64 組裡至少 52 組相同
# 太素的頁：左右相鄰兩格明暗差至少 STRONG_DIFF 灰階的位元不到 MIN_STRONG_BITS 個 → 不算 dHash（初始值；依據：合成頁量測，見測試）
STRONG_DIFF = 2.0
MIN_STRONG_BITS = 16
# 字太少的文件不算文字指紋（初始值；依據：短句到處都有，見模組說明）
MIN_SHINGLES = 8

# 鴿籠分段：漢明距離 ≤ 6 的兩個 64 位元值，切成 7 段至少有一段完全相同；
# MinHash 64 組裡不同的 ≤ 12 組，切成 13 段至少有一段完全相同。先用段找候選，再算真的距離（結果與兩兩比對完全一樣）。
_DH_BANDS = [(0, 9), (9, 18), (18, 27), (27, 36), (36, 45), (45, 54), (54, 64)]
_MH_BANDS = [(i * 5, min(i * 5 + 5, NUM_PERM)) for i in range(13)]
assert len(_DH_BANDS) == HAMMING_MAX + 1 and len(_MH_BANDS) == NUM_PERM - MIN_MATCH + 1


# ---------------------------------------------------------------- 指紋


def page_dhash(image: Any) -> Optional[int]:
    """PIL 影像 → 9×8 灰階 dHash（64 位元整數；第 r 列第 c 個位元 = 左格比右格亮）。
    頁面太素（明暗差夠大的位元不到 MIN_STRONG_BITS 個）→ None：這種頁任兩張都很像，不能拿來判斷是不是同一份內容。"""
    from PIL import Image

    im = image
    if im.mode in ("RGBA", "LA", "PA") or (im.mode == "P" and "transparency" in im.info):
        im = im.convert("RGBA")
        bg = Image.new("RGBA", im.size, (255, 255, 255, 255))
        im = Image.alpha_composite(bg, im)  # 透明的地方當白紙
    g = im.convert("L").convert("F").resize((DHASH_W, DHASH_H), Image.Resampling.BOX)
    a = np.asarray(g, dtype=np.float64).reshape(DHASH_H, DHASH_W)
    d = a[:, :-1] - a[:, 1:]
    if int((np.abs(d) >= STRONG_DIFF).sum()) < MIN_STRONG_BITS:
        return None
    bits = (d > 0).reshape(-1)
    v = 0
    for b in bits:
        v = (v << 1) | int(b)
    return v


def hamming(a: int, b: int) -> int:
    return (int(a) ^ int(b)).bit_count()


def _normalize(text: str) -> str:
    t = unicodedata.normalize("NFKC", text or "").casefold()
    return "".join(ch for ch in t if not ch.isspace())


def _seeds(root: paths.Root) -> tuple[np.ndarray, bytes]:
    """由鹽導出 64 個 64 位元種子與片段雜湊的金鑰。"""
    s = paths.salt(root)
    seed = hashlib.sha256(s + b"mortise.groups.minhash").digest()
    seeds = np.array([int.from_bytes(hashlib.sha256(seed + i.to_bytes(2, "big")).digest()[:8], "big")
                      for i in range(NUM_PERM)], dtype=np.uint64)
    key = hashlib.sha256(s + b"mortise.groups.shingle").digest()
    return seeds, key


_M1 = np.uint64(0xBF58476D1CE4E5B9)
_M2 = np.uint64(0x94D049BB133111EB)
_S30, _S27, _S31 = np.uint64(30), np.uint64(27), np.uint64(31)


def _mix(z: np.ndarray) -> np.ndarray:
    """splitmix64 的收尾混合：64 位元上的一對一函數，輸入差一個位元、輸出約一半位元不同。陣列乘法超過 64 位元時自動繞回。"""
    z = (z ^ (z >> _S30)) * _M1
    z = (z ^ (z >> _S27)) * _M2
    return z ^ (z >> _S31)


def text_minhash(text: str, root: paths.Root = None, *, min_shingles: int = MIN_SHINGLES) -> list[int]:
    """③文字 → 64 個加鹽 MinHash 值（只在本機算）。先做 NFKC、轉小寫、去掉空白，再切 5 字片段。
    第 i 組雜湊 = mix(片段的加鹽 64 位元雜湊 XOR 第 i 個種子)，取所有片段的最小值。
    不同片段不到 min_shingles 個 → []（字太少，見模組說明）。"""
    t = _normalize(text)
    if not t:
        return []
    if len(t) < SHINGLE:
        sh = {t}
    else:
        sh = {t[i:i + SHINGLE] for i in range(len(t) - SHINGLE + 1)}
    if len(sh) < max(1, int(min_shingles)):
        return []
    seeds, key = _seeds(root)
    xs = np.fromiter(
        (int.from_bytes(hashlib.blake2b(s.encode("utf-8"), digest_size=8, key=key).digest(), "big") for s in sh),
        dtype=np.uint64, count=len(sh))
    out = np.full(NUM_PERM, np.iinfo(np.uint64).max, dtype=np.uint64)
    with np.errstate(over="ignore"):
        for i in range(0, len(xs), 4096):  # 分塊算，記憶體不會隨字數暴增
            v = _mix(xs[i:i + 4096, None] ^ seeds[None, :])
            np.minimum(out, v.min(axis=0), out=out)
    return [int(x) for x in out]


def similar(a: list[int], b: list[int]) -> float:
    """兩份文字指紋估出的 Jaccard（相同的組數 / 64）。任一邊是空的或長度不同 → 0.0。"""
    if not a or not b or len(a) != len(b):
        return 0.0
    return sum(1 for x, y in zip(a, b) if x == y) / len(a)


def _mask(root: paths.Root) -> int:
    return int.from_bytes(hashlib.sha256(paths.salt(root) + b"mortise.groups.dhash-mask").digest()[:8], "big")


# ---------------------------------------------------------------- 索引（增量快取的聯集尋找）


class _Index:
    __slots__ = ("ino", "offset", "jobs", "docs", "dhs", "mhs", "parent", "by_job", "by_doc", "dh_bands", "mh_bands")

    def __init__(self) -> None:
        self.ino = -1
        self.offset = 0
        self.jobs: list[str] = []
        self.docs: list[str] = []
        self.dhs: list[tuple[int, ...]] = []
        self.mhs: list[tuple[int, ...]] = []
        self.parent: list[int] = []
        self.by_job: dict[str, list[int]] = {}
        self.by_doc: dict[str, int] = {}
        self.dh_bands: list[dict[int, list[tuple[int, int]]]] = [{} for _ in _DH_BANDS]
        self.mh_bands: list[dict[tuple[int, ...], list[int]]] = [{} for _ in _MH_BANDS]

    def find(self, i: int) -> int:
        p = self.parent
        r = i
        while p[r] != r:
            r = p[r]
        while p[i] != r:  # 路徑壓縮
            p[i], i = r, p[i]
        return r

    def union(self, i: int, j: int) -> None:
        ri, rj = self.find(i), self.find(j)
        if ri != rj:  # 根永遠是比較早的那一列 → 群組 id 是群裡最早那份文件
            lo, hi = (ri, rj) if ri < rj else (rj, ri)
            self.parent[hi] = lo

    def add(self, job: str, doc: str, dh: Iterable[int], mh: Iterable[int]) -> int:
        k = len(self.jobs)
        dh_t, mh_t = tuple(int(x) for x in dh), tuple(int(x) for x in mh)
        self.jobs.append(job)
        self.docs.append(doc)
        self.dhs.append(dh_t)
        self.mhs.append(mh_t if len(mh_t) == NUM_PERM else ())
        self.parent.append(k)
        for prev in self.by_job.get(job, ()):  # 同一份工作
            self.union(prev, k)
        if doc in self.by_doc:  # 同一個 doc_id
            self.union(self.by_doc[doc], k)
        else:
            self.by_doc[doc] = k
        self.by_job.setdefault(job, []).append(k)
        for h in set(dh_t):  # 任一頁漢明距離 ≤ 6
            seen: set[int] = set()
            for bi, (lo, hi) in enumerate(_DH_BANDS):
                key = (h >> lo) & ((1 << (hi - lo)) - 1)
                bucket = self.dh_bands[bi].setdefault(key, [])
                for j, hj in bucket:
                    if j != k and j not in seen and hamming(h, hj) <= HAMMING_MAX:
                        seen.add(j)
                        self.union(j, k)
                bucket.append((k, h))
        if self.mhs[k]:  # 文字指紋 Jaccard ≥ 0.8
            m = self.mhs[k]
            done: set[int] = set()
            for bi, (lo, hi) in enumerate(_MH_BANDS):
                bucket2 = self.mh_bands[bi].setdefault(m[lo:hi], [])
                for j in bucket2:
                    if j not in done:
                        done.add(j)
                        if sum(1 for x, y in zip(m, self.mhs[j]) if x == y) >= MIN_MATCH:
                            self.union(j, k)
                bucket2.append(k)
        return k

    def group(self, i: int) -> str:
        return self.docs[self.find(i)]


_CACHE: dict[str, _Index] = {}
_CACHE_LOCK = threading.Lock()


def _load(root: paths.Root) -> _Index:
    """依檔案的 inode 與大小增量讀新列；檔案被改寫（forget）就從頭建。回傳的物件只能在 _CACHE_LOCK 內用。"""
    f = paths.groups_index(root)
    key = str(f.absolute())
    idx = _CACHE.get(key)
    if idx is None:
        idx = _CACHE[key] = _Index()
    try:
        s = os.stat(f)
    except FileNotFoundError:
        if idx.ino != -1 or idx.jobs:
            idx = _CACHE[key] = _Index()
        return idx
    if s.st_ino != idx.ino or s.st_size < idx.offset:
        idx = _CACHE[key] = _Index()
        idx.ino = s.st_ino
    if s.st_size == idx.offset:
        return idx
    with open(f, "rb") as fh:
        fh.seek(idx.offset)
        chunk = fh.read(s.st_size - idx.offset)
    end = chunk.rfind(b"\n")
    if end < 0:
        return idx
    for line in chunk[: end + 1].splitlines():
        try:
            r = json.loads(line)
            job, doc = r["job"], r["doc"]
            dh, mh = r.get("dh") or [], r.get("mh") or []
        except (ValueError, KeyError, TypeError):
            continue
        if isinstance(job, str) and isinstance(doc, str) and isinstance(dh, list) and isinstance(mh, list):
            try:
                idx.add(job, doc, dh, mh)
            except (TypeError, ValueError):
                continue
    idx.offset += end + 1
    return idx


def assign(job_id: str, doc_id: str, dhashes: Iterable[Optional[int]], minhash: list[int], root: paths.Root = None,
           *, wait_s: Optional[float] = 5.0) -> Optional[str]:
    """把一份工作記進群組索引，回傳它現在的群組 id（16 碼）。
    dhashes 是每一頁的 page_dhash()（None 的頁略過）；minhash 是 text_minhash()（[] 表示不比文字）。
    在 ledger 鎖內：這份工作有有效墓碑 → 不寫、回 None。同一份工作已經有一模一樣的列 → 不重寫，直接回群組。
    拿不到鎖 → locks.LockBusy。"""
    mask = _mask(root)
    dh = sorted({int(h) ^ mask for h in dhashes if h is not None})
    mh = [int(x) for x in (minhash or [])]
    job_h, doc_h = paths.salted(job_id, root), paths.salted(doc_id, root)
    row = GroupIndexRow(t=paths.iso(), job=job_h, doc=doc_h, dh=dh, mh=mh).model_dump(mode="json")
    f = paths.groups_index(root)
    with locks.hold("ledger", wait_s, root):
        if tombstones.is_dead(job_id, root):
            return None
        with _CACHE_LOCK:
            idx = _load(root)
            for i in idx.by_job.get(job_h, ()):
                if idx.docs[i] == doc_h and list(idx.dhs[i]) == dh and list(idx.mhs[i]) == (mh if len(mh) == NUM_PERM else []):
                    return idx.group(i)
        f.parent.mkdir(parents=True, exist_ok=True)
        data = (json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
        fd = os.open(f, os.O_RDWR | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            size = os.fstat(fd).st_size
            if size and os.pread(fd, 1, size - 1) != b"\n":
                data = b"\n" + data
            os.write(fd, data)
        finally:
            os.close(fd)
        with _CACHE_LOCK:
            idx = _load(root)
            rows = idx.by_job.get(job_h)
            return idx.group(rows[-1]) if rows else None


def group_of(job_id: str, root: paths.Root = None) -> Optional[str]:
    """這份工作現在的群組 id；索引裡沒有 → None。不拿鎖（讀的時候算）。"""
    return group_of_hash(paths.salted(job_id, root), root)


def group_of_hash(job_hash: str, root: paths.Root = None) -> Optional[str]:
    """同 group_of，但給的是加鹽的工作值。"""
    with _CACHE_LOCK:
        idx = _load(root)
        rows = idx.by_job.get(job_hash)
        return idx.group(rows[0]) if rows else None


def canonical(group_id: str, root: paths.Root = None) -> Optional[str]:
    """帳本裡記的群組 id 是「寫入當時」的；之後有新文件把兩群接起來，群組 id 會變成比較早的那一個。
    建教材時用這個換成現在的群組 id；索引裡已經沒有這份文件 → None。"""
    with _CACHE_LOCK:
        idx = _load(root)
        i = idx.by_doc.get(group_id)
        return idx.group(i) if i is not None else None


def snapshot(root: paths.Root = None) -> dict[str, str]:
    """{加鹽工作值: 現在的群組 id}，給建教材、防漏題一次取用。"""
    with _CACHE_LOCK:
        idx = _load(root)
        return {job: idx.group(rows[0]) for job, rows in idx.by_job.items()}


def forget(job_id: str, root: paths.Root = None) -> int:
    """把這份工作的列從群組索引刪掉（暫存檔改名）。給 ledger.forget_job 在鎖內呼叫；自己也拿 ledger 鎖（可重入）。回傳刪幾列。"""
    job_h = paths.salted(job_id, root)
    f = paths.groups_index(root)
    with locks.hold("ledger", None, root):
        try:
            raw = f.read_bytes()
        except FileNotFoundError:
            return 0
        kept: list[bytes] = []
        removed = 0
        for line in raw.splitlines():
            if not line.strip():
                continue
            try:
                r = json.loads(line)
            except ValueError:
                removed += 1  # 壞列（可能是這份工作寫到一半的）一併清掉
                continue
            if isinstance(r, dict) and r.get("job") == job_h:
                removed += 1
                continue
            kept.append(line + b"\n")
        if removed:
            paths.atomic_write(f, b"".join(kept))
        return removed


def page_count(root: paths.Root = None) -> dict[str, int]:
    """索引的大小（給狀態頁與量測）：{"docs": 列數, "groups": 群組數, "pages": 有 dHash 的頁數}。"""
    with _CACHE_LOCK:
        idx = _load(root)
        n = len(idx.jobs)
        return {"docs": n, "groups": len({idx.find(i) for i in range(n)}), "pages": sum(len(d) for d in idx.dhs)}
