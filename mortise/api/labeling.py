"""快速檢查（快速標註）的 API（掛在 app.py：app.include_router(labeling_router)）。

系統挑出最沒把握的地方，一題一題給使用者判斷「對／錯」（錯的可以順手打正確的字），變成信心值校準與文字辨識的訓練資料。

    GET  /api/jobs/{id}/label-queue?limit=20     要問的題目（見 queue 的說明）
    GET  /api/jobs/{id}/pages/{n}/crop?box=x0,y0,x1,y1&width=720[&focus=x0,y0,x1,y1]   原圖（攤平後的工作影像）上的一塊，JPEG；
                                                 有 focus 時那一塊以外的地方刷淡（讓人一眼看出問的是哪一行）
    POST /api/jobs/{id}/labels                   回答（一次可以送好幾筆；同一個 answer_id 重送不會重複）
    POST /api/jobs/{id}/labels/undo              復原一題（指定 answer_id，或最後一題）；已經套用的修正不能復原
    GET  /api/jobs/{id}/labels                   回答的統計、還沒套用的修正（CorrectionIn 格式）、還差幾筆可以校準信心值
    POST /api/jobs/{id}/labels/apply             一次套用所有還沒套用的修正（從③重跑；網頁改用 POST /corrections 送同一批，才看得到進度）

題目（label-queue 的 questions，每題）：
    id、kind（text_line：③的文字行；table_cell：表格裡的字（也是③的文字行）；role：④的段落角色）、page（從 1 起算）、
    element_id、field（text 或 role）、target_stage（3 或 4）、image（裁切圖網址，前端可以加 &width=）、box（裁切範圍，頁寬為 1 的相對單位）、
    focus（文字題：那一行本身的範圍，單位同 box；裁切圖上這個範圍以外會刷淡。角色題是 null）、
    system_value（系統的答案）、confidence（系統的信心值）、choices（role 題的選項）、
    reason（為什麼挑這題：{"code": "low_confidence", "rank", "of"} 或 {"code": "random_check", "stratum"}）、
    sampling（抽題方式與機率，見 mortise/eval/feedback.py 開頭「五」）。

怎麼挑題（DEFAULT_PARAMS）：
    每次 limit 題裡，random_share（30%）是「依信心區間分層隨機抽」的，其餘 70% 是「最沒把握的」（信心值最低的先出）。
    為什麼混：只挑低信心的題目，信心值校準會只看到低信心區間（高信心區間沒有樣本、只能外插），所以每個信心區間都要隨機抽一些；
    但使用者的時間有限，大部分題目還是給最可能錯的地方（最有機會改到錯字，也是文字辨識最需要的訓練資料）。
    分層：題目依種類（文字、角色）與信心區間（strata_cuts：0.5、0.7、0.85、0.95）分層；每一層的題目依一個固定的隨機數 u
    （由工作編號與題目編號算出，每次都一樣）排成隨機順序，分層抽題就是「依序取下一題」，所以抽到的機率是（位置 + 1）÷ 層的大小。
    名額先依種類分（文字 80%、角色 20%），同一種類裡「目前抽得最少的層」先抽（各信心區間的樣本數盡量一樣多）。
    最沒把握的：依 1 − 信心值排序；角色題最多佔 role_uncertain_share（文字題不夠時不限）。出題順序是文字題在前、角色題在後
    （各自由最沒把握的開始）：讀字是最主要的事，角色的信心值又常常整批一樣低，不讓它們佔掉開頭。
    兩種抽法的題目交錯出現（使用者中途停下時兩種都有）。已經回答（含跳過）的、已經被使用者修正的元素不再出題。

回答怎麼存：工作目錄 labels/labels.json（隨工作在保留期限後刪除）。每筆回答帶著當時的題目（系統值與信心值快照、抽題方式）。
    轉成回饋格式（mortise.feedback/1）的方法在 mortise/eval/feedback.py 的 labels_feedback_items：
    「對」→ confirmation；「錯」→ issue（correct = false，附快照）；打了正確的字 → 使用者修正單（信心值 1.0）。
    修正不會每題都重跑：使用者按「套用修正」時一次送出（從③重跑）；套用後就是一般的使用者修正，鎖定、之後重跑不會被覆蓋，
    這一題也不能再復原。
隱私：只有上傳時勾了「用我的檔案幫忙改善辨識」的工作，確認與標錯才同步進回饋資料庫（工作目錄/_feedback/samples/ 的 .feedback.json，
    快速檢查來的項目每次整批換新，所以復原、重送都不會留下多的）；套用的修正走一般修正的路（api/jobs.py 的 record_corrections）。
    沒勾的工作，資料只留在工作目錄，要從「檔案」選單匯出回饋包才帶得走（feedback_api.py 的匯出呼叫 feedback.add_job_labels）。

已知限制：
- 只問③的文字行與④的段落角色；照片的紙張大小由結果卡片的尺寸按鈕確認（「對」要送尺寸修正單，校準時會被算成「被修正」，所以不放進這裡）。
- 原生 PDF 的文字是精確擷取的（信心值 1.0），不出文字題，只有角色題。
- 抽到的機率依出題當時的層大小計算；「跳過」與使用者先在別處改過的元素視為與對錯無關的缺漏（見 feedback.py「五」）。
"""

from __future__ import annotations

import hashlib
import io
import json
import math
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Optional

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response
from PIL import Image
from pydantic import BaseModel, Field

router = APIRouter()

DEFAULT_PARAMS: dict[str, Any] = {
    "limit_default": 20,  # 一次出幾題（題）：約 1 分鐘（每題 2 到 3 秒）
    "limit_max": 60,  # 一次最多出幾題（題）
    "random_share": 0.3,  # 分層隨機抽的比例（0 到 1）：20 題裡 6 題。理由見開頭「怎麼挑題」
    "strata_cuts": [0.5, 0.7, 0.85, 0.95],  # 信心區間的分界：0.5、0.7 是 calibrate 10 個等寬分箱的邊界；0.85、0.95 把高信心那一段切細（多數的行在 0.85 以上）。一個箱跨兩層時靠權重修正（feedback.label_design_weights）。試過再加 0.99、0.999（合成掃描有九成的行在 0.95 以上）：信心值擠在 1 附近的合成母體模擬（20 份工作各答 20 題、100 次），校準後的平均誤差 0.039，沒有比現在的 0.033 好，所以不加（2026-12-06）
    "group_share": {"text": 0.8, "role": 0.2},  # 分層隨機抽的名額怎麼分給兩種題目（20 題時：文字 5 題、角色 1 題）
    "role_uncertain_share": 0.15,  # 「最沒把握的」名額裡角色題最多佔多少（文字題不夠時不限）
    "crop_pad_x_em": 0.8,  # 文字行的裁切：左右各留幾個行高
    "crop_pad_y_em": 0.5,  # 上下各留幾個行高
    "crop_pad_par": 0.015,  # 段落（角色題）的裁切：四周各留多少（頁寬的比例）
    "crop_width_default": 720,  # 裁切圖預設寬度（像素）：手機卡片約 360 CSS 像素 × 2 倍
    "crop_width_max": 1600,  # 裁切圖寬度上限（像素）
    "crop_upscale_max": 3.0,  # 最多放大幾倍（短短一行字不要放大成一大片糊的圖）
    "crop_jpeg_quality": 85,  # JPEG 品質（1 到 100）
    "crop_dim_outside": 0.5,  # （初始值）文字題的裁切圖：那一行以外的地方混入多少白色（0 不刷淡，1 全白）。依據：表格、行距小的段落裁出來會看到上下兩行完整的字（合成照片的表格題看得到三列），不刷淡分不出問的是哪一行；0.5 時旁邊的字還讀得出來
}

ROLE_CHOICES = ["title", "subtitle", "body", "caption", "header", "footer", "page_number", "footnote"]


def _jobs():
    """app.py 的工作管理員（呼叫時才取：測試會 reload app 模組）。"""
    from . import app as appmod

    return appmod.JOBS


def _params() -> dict[str, Any]:
    from . import app as appmod

    p = dict(DEFAULT_PARAMS)
    p.update(appmod.CFG.section("labeling") or {})
    return p


def _pipe(job_id: str):
    try:
        return _jobs().pipeline(job_id)
    except KeyError:
        raise HTTPException(404, "找不到這份工作（可能已過保留期限而刪除）。")


# ====================================================================== 回答的存放（工作目錄 labels/labels.json）

_LOCKS: dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()


def _lock(pipe) -> threading.Lock:
    key = str(Path(pipe.dir).resolve())
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(key, threading.Lock())


def _read(pipe) -> dict[str, Any]:
    from ..eval.feedback import LABELS_SCHEMA, job_labels

    data = job_labels(pipe.dir)
    data.setdefault("schema", LABELS_SCHEMA)
    data.setdefault("served", {})
    data.setdefault("answers", [])
    return data


def _write(pipe, data: dict[str, Any]) -> None:
    from ..eval.feedback import LABELS_FILE
    from ..pipeline.store import atomic_write_text

    path = Path(pipe.dir) / LABELS_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=1, default=str))


# ====================================================================== 候選題目

_ART: dict[tuple, Any] = {}
_ART_LOCK = threading.Lock()


def _artifacts(pipe):
    """出題要用的產物（①的頁數、②的頁面、③的元素、④的版面），依內容雜湊留在記憶體裡重用（最多 4 份工作）。"""
    from ..artifacts import ElementList, Layout, PageSpec, SourceDoc

    st = pipe.store
    if not st.has("s1/source_doc") or not st.has("s4/layout"):
        raise HTTPException(409, "這份工作還沒處理到這一步。")
    doc = st.load("s1/source_doc", SourceDoc)
    tags = [f"page-{r.page_index + 1:03d}" for r in doc.pages]
    names = [f"s2/{t}" for t in tags] + [f"s3/{t}" for t in tags] + ["s4/layout"]
    if not all(st.has(n) for n in names):
        raise HTTPException(409, "這份工作還沒處理到這一步。")
    key = (str(pipe.dir), tuple(st.hash_of(n) for n in names))
    with _ART_LOCK:
        hit = _ART.get(key)
    if hit is not None:
        return hit
    specs = [st.load(f"s2/{t}", PageSpec) for t in tags]
    elements = [st.load(f"s3/{t}", ElementList) for t in tags]
    layout = st.load("s4/layout", Layout)
    out = (specs, elements, layout)
    with _ART_LOCK:
        _ART[key] = out
        while len(_ART) > 4:
            _ART.pop(next(iter(_ART)))
    return out


@dataclass
class Cand:
    id: str
    kind: str  # text_line、table_cell、role
    group: str  # text、role（分層用）
    page_index: int
    element_id: str
    field: str
    target_stage: int
    system_value: Any
    confidence: float
    box: tuple[float, float, float, float]  # 裁切範圍（相對單位，頁寬為 1）
    u: float = 0.0
    stratum: str = ""
    focus: Optional[tuple[float, float, float, float]] = None  # 文字題：那一行本身的範圍（裁切圖上以外的地方刷淡）


def _u01(*parts: Any) -> float:
    h = hashlib.sha256("|".join(str(p) for p in parts).encode("utf-8")).digest()
    return int.from_bytes(h[:8], "big") / 2.0**64


def question_id(group: str, page_index: int, element_id: str, field: str) -> str:
    return "q-" + hashlib.sha256(f"{group}|{page_index}|{element_id}|{field}".encode("utf-8")).hexdigest()[:12]


def _stratum(group: str, conf: float, cuts: list[float]) -> str:
    edges = [0.0] + [float(c) for c in cuts] + [1.0]
    for lo, hi in zip(edges[:-1], edges[1:]):
        if conf < hi or hi >= 1.0:
            return f"{group}:{lo:.2f}-{hi:.2f}"
    return f"{group}:{edges[-2]:.2f}-1.00"


def _pad_box(b: tuple[float, float, float, float], px: float, py: float, aspect: float) -> tuple[float, float, float, float]:
    x0, y0, x1, y1 = b
    return (max(0.0, x0 - px), max(0.0, y0 - py), min(1.0, x1 + px), min(aspect, y1 + py))


def _user_targets(pipe) -> set[tuple]:
    """使用者已經修正過的目標：（頁、元素、欄位）。"""
    out = set()
    for c in pipe.corrections:
        if getattr(c.source, "value", c.source) != "user" or not c.element_id:
            continue
        out.add((c.page_index or 0, c.element_id, c.field))
    return out


def candidates(pipe, job_id: str, params: Optional[dict] = None) -> list[Cand]:
    """這份工作所有可以出的題目（還沒排除已經回答的）。"""
    p = params or _params()
    specs, elements, layout = _artifacts(pipe)
    corrected = _user_targets(pipe)
    out: list[Cand] = []
    for el in elements:
        pi = el.page_index
        spec = specs[pi] if pi < len(specs) else None
        if spec is None:
            continue
        aspect = float(spec.working_image_size[1]) / max(1.0, float(spec.working_image_size[0]))
        lay = next((pl for pl in layout.pages if pl.page_index == pi), None)
        par_of_line: dict[str, str] = {}
        box_of_par: dict[str, str] = {}
        in_table: set[str] = set()
        if lay is not None:
            for par in lay.paragraphs:
                for lid in par.line_ids:
                    par_of_line[lid] = par.id
            for tb in lay.text_boxes:
                for pid in tb.paragraph_ids:
                    box_of_par[pid] = tb.id
            for t in lay.tables:
                for c in t.cells:
                    in_table.update(c.paragraph_ids)
        for line in el.texts:
            text = line.text
            if line.hidden or not text.strip() or line.text_confidence is None:
                continue
            par = par_of_line.get(line.id)
            if (pi, line.id, "text") in corrected or (par and (pi, par, "text") in corrected) or (par and (pi, box_of_par.get(par), "text") in corrected):
                continue  # 使用者已經改過這一行（或它所在的段落、文字框）
            b = line.quad.bbox
            h = max(1e-4, b[3] - b[1])
            kind = "table_cell" if par in in_table else "text_line"
            out.append(Cand(question_id("text", pi, line.id, "text"), kind, "text", pi, line.id, "text", 3, text, float(line.text_confidence),
                            _pad_box(b, p["crop_pad_x_em"] * h, p["crop_pad_y_em"] * h, aspect), focus=(float(b[0]), float(b[1]), float(b[2]), float(b[3]))))
        if lay is None:
            continue
        for par in lay.paragraphs:
            if par.id in in_table or par.role.locked or (pi, par.id, "role") in corrected:
                continue
            conf = float(par.role.confidence)
            if conf >= 0.999:  # 精確的（例如原生 PDF 的標記）不問
                continue
            b = par.quad.bbox
            out.append(Cand(question_id("role", pi, par.id, "role"), "role", "role", pi, par.id, "role", 4, par.role.value.value, conf,
                            _pad_box(b, p["crop_pad_par"], p["crop_pad_par"], aspect)))
    cuts = list(p["strata_cuts"])
    for c in out:
        c.u = _u01(job_id, c.id)
        c.stratum = _stratum(c.group, c.confidence, cuts)
    return out


# ====================================================================== 挑題


def _answered(labels: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """題目編號 → 最後一次的回答。"""
    out: dict[str, dict[str, Any]] = {}
    for a in labels.get("answers", []):
        out[a.get("question_id")] = a
    return out


def select(cands: list[Cand], labels: dict[str, Any], limit: int, params: Optional[dict] = None) -> list[tuple[Cand, dict[str, Any]]]:
    """挑題（方法見開頭「怎麼挑題」）。回傳（題目、抽題資訊 sampling）依出題順序。"""
    p = params or _params()
    answered = _answered(labels)
    skipped = {qid for qid, a in answered.items() if a.get("answer") == "skip"}
    done = {qid for qid, a in answered.items() if a.get("answer") in ("right", "wrong")}
    pool = [c for c in cands if c.id not in skipped]  # 層的母體：跳過的不算（視為缺漏）
    strata: dict[str, list[Cand]] = {}
    for c in pool:
        strata.setdefault(c.stratum, []).append(c)
    for v in strata.values():
        v.sort(key=lambda c: (c.u, c.id))
    rank = {c.id: i for v in strata.values() for i, c in enumerate(v)}
    open_ = [c for c in pool if c.id not in done]
    if not open_ or limit <= 0:
        return []
    n_rand = min(len(open_), int(round(limit * float(p["random_share"]))))
    if limit >= 3 and n_rand == 0 and float(p["random_share"]) > 0:
        n_rand = 1
    # 每一層目前分層抽到、已經回答的題數（各層盡量一樣多）
    have: dict[str, int] = {}
    for a in answered.values():
        s = ((a.get("question") or {}).get("sampling") or {})
        if a.get("answer") in ("right", "wrong") and s.get("method") == "stratified":
            have[s.get("stratum")] = have.get(s.get("stratum"), 0) + 1
    groups = sorted({c.group for c in open_})
    share = {g: float(p["group_share"].get(g, 0.0)) for g in groups}
    tot = sum(share.values()) or 1.0
    quota = {g: int(round(n_rand * share[g] / tot)) for g in groups}
    while sum(quota.values()) > n_rand:
        g = max(quota, key=lambda k: quota[k])
        quota[g] -= 1
    while sum(quota.values()) < n_rand:
        g = max(groups, key=lambda k: share[k])
        quota[g] += 1
    picked: dict[str, tuple[Cand, dict[str, Any]]] = {}
    nexts = {h: [c for c in v if c.id not in done] for h, v in strata.items()}
    extra = 0
    for g in sorted(groups, key=lambda k: -share[k]):
        want = quota[g] + extra
        extra = 0
        hs = [h for h in nexts if h.startswith(g + ":")]
        while want > 0:
            avail = [h for h in hs if nexts[h]]
            if not avail:
                extra = want  # 這種題目抽完了：名額給下一種
                break
            # 目前抽得最少的層先抽；一樣多時信心值高的層先（「最沒把握的」很少挑到高信心的題目）
            h = min(avail, key=lambda k: (have.get(k, 0), -float(k.split(":")[1].split("-")[0])))
            c = nexts[h].pop(0)
            have[h] = have.get(h, 0) + 1
            n_h = len(strata[h])
            picked[c.id] = (c, {"method": "stratified", "stratum": h, "stratum_size": n_h, "stratum_rank": rank[c.id],
                                "inclusion_probability": round((rank[c.id] + 1) / n_h, 6), "u": round(c.u, 6)})
            want -= 1
    rest = sorted((c for c in open_ if c.id not in picked), key=lambda c: (c.confidence, c.u))
    n_unc = min(len(rest), limit - len(picked))
    n_text = sum(1 for c in rest if c.group == "text")
    role_cap = n_unc if n_text < n_unc else max(1, int(math.floor(n_unc * float(p["role_uncertain_share"]))))
    unc: list[tuple[Cand, dict[str, Any]]] = []
    n_role = 0
    for i, c in enumerate(rest):
        if len(unc) >= n_unc:
            break
        if c.group == "role":
            if n_role >= role_cap:
                continue
            n_role += 1
        unc.append((c, {"method": "uncertain", "stratum": c.stratum, "stratum_size": len(strata[c.stratum]), "stratum_rank": rank[c.id],
                        "inclusion_probability": 1.0, "priority_rank": i + 1, "u": round(c.u, 6)}))
    # 文字題先問、角色題排後面（各自仍由最沒把握的開始）：讀字是最主要的事，使用者中途停下時先拿到的是文字的答案；
    # 角色的信心值常常整批一樣低（例如照片的內文都是 0.6），不要讓它們佔掉開頭
    unc.sort(key=lambda t: t[0].group != "text")
    rand = sorted(picked.values(), key=lambda t: (t[0].u, t[0].id))
    total = len(unc) + len(rand)
    slots = {min(total - 1, int((k + 0.5) * total / len(rand))) for k in range(len(rand))} if rand else set()
    out: list[tuple[Cand, dict[str, Any]]] = []
    ri = ui = 0
    for pos in range(total):
        if (pos in slots and ri < len(rand)) or ui >= len(unc):
            out.append(rand[ri])
            ri += 1
        else:
            out.append(unc[ui])
            ui += 1
    return out


def _question_json(job_id: str, c: Cand, sampling: dict[str, Any], low_rank: dict[str, int], n_open: int, width: int) -> dict[str, Any]:
    box = [round(v, 5) for v in c.box]
    reason = ({"code": "random_check", "stratum": sampling["stratum"].split(":")[1], "confidence": round(c.confidence, 4)}
              if sampling["method"] == "stratified" else {"code": "low_confidence", "rank": low_rank.get(c.id), "of": n_open, "confidence": round(c.confidence, 4)})
    q = {"id": c.id, "kind": c.kind, "page": c.page_index + 1, "page_index": c.page_index, "element_id": c.element_id, "field": c.field,
         "target_stage": c.target_stage, "box": box, "system_value": c.system_value, "confidence": round(c.confidence, 6), "reason": reason,
         "sampling": sampling, "choices": ROLE_CHOICES if c.field == "role" else None}
    q["focus"] = [round(v, 5) for v in c.focus] if c.focus else None
    q["image"] = crop_url(job_id, c.page_index + 1, box, width, q["focus"])
    return q


def crop_url(job_id: str, page: int, box: list[float], width: Optional[int] = None, focus: Optional[list[float]] = None) -> str:
    url = f"/api/jobs/{job_id}/pages/{page}/crop?box={','.join(f'{v:.5f}' for v in box)}"
    if focus:
        url += f"&focus={','.join(f'{v:.5f}' for v in focus)}"
    return url + (f"&width={int(width)}" if width else "")


@router.get("/api/jobs/{job_id}/label-queue")
def label_queue(job_id: str, limit: Optional[int] = Query(None, ge=1, le=200), width: Optional[int] = Query(None, ge=64, le=4000)) -> dict[str, Any]:
    """要問的題目（依出題順序）。工作還在處理中（例如剛套用修正正在重跑）時回 409。
    回傳 {"questions": [...], "candidates": 可以出的題目總數, "open": 還沒回答的, "policy": 挑題的比例, "elapsed_ms": 挑題花的時間}。"""
    t0 = time.perf_counter()
    pipe = _pipe(job_id)
    st = _jobs().status(job_id)
    if st["status"] in ("queued", "running"):
        raise HTTPException(409, "這份工作正在處理中（例如剛套用修正正在重跑），請稍候再開始。")
    p = _params()
    n = min(int(limit or p["limit_default"]), int(p["limit_max"]))
    cands = candidates(pipe, job_id, p)
    with _lock(pipe):
        labels = _read(pipe)
        picks = select(cands, labels, n, p)
        answered = _answered(labels)
        open_ = sorted((c for c in cands if c.id not in answered), key=lambda c: (c.confidence, c.u))
        low_rank = {c.id: i + 1 for i, c in enumerate(open_)}
        w = min(int(width or p["crop_width_default"]), int(p["crop_width_max"]))
        qs = [_question_json(job_id, c, s, low_rank, len(open_), w) for c, s in picks]
        now = time.time()
        for q in qs:  # 記下出過的題目（回答時用這份快照：使用者判斷的就是這個值）
            labels["served"][q["id"]] = {**{k: v for k, v in q.items() if k != "image"}, "served_at": now}
        if qs:
            _write(pipe, labels)
    return {"questions": qs, "candidates": len(cands), "open": len(open_),
            "policy": {"random_share": p["random_share"], "strata_cuts": p["strata_cuts"], "group_share": p["group_share"]},
            "elapsed_ms": round(1000 * (time.perf_counter() - t0), 1)}


# ====================================================================== 裁切圖

_IMG: dict[tuple, Image.Image] = {}
_IMG_LOCK = threading.Lock()


def _working_image(pipe, n: int):
    from ..artifacts import PageSpec

    name = f"s2/page-{n:03d}"
    if not pipe.store.has(name):
        raise HTTPException(409, "這份工作還沒處理到這一步。")
    key = (str(pipe.dir), n, pipe.store.hash_of(name))
    with _IMG_LOCK:
        hit = _IMG.get(key)
    if hit is not None:
        return key[2], hit
    spec = pipe.store.load(name, PageSpec)
    with Image.open(pipe.store.blob_path(spec.working_image)) as im0:
        im = im0.convert("RGB")
    with _IMG_LOCK:
        _IMG[key] = im
        while len(_IMG) > 3:
            _IMG.pop(next(iter(_IMG)))
    return key[2], im


@router.get("/api/jobs/{job_id}/pages/{n}/crop")
def page_crop(request: Request, job_id: str, n: int, box: str = Query(..., description="x0,y0,x1,y1（頁寬為 1 的相對單位，原點左上）"),
              width: Optional[int] = Query(None, ge=32, le=4000),
              focus: Optional[str] = Query(None, description="x0,y0,x1,y1（單位同 box）：這個範圍以外的地方刷淡")) -> Response:
    """攤平後的工作影像（③辨識看的那一張）上的一塊，JPEG。寬度不超過 crop_width_max，也不放大超過 crop_upscale_max 倍。
    有 focus 時，那個範圍以外的地方混入白色（crop_dim_outside），讓人一眼看出問的是哪一行；這張圖只給人看，不是訓練資料
    （訓練用的行影像由 eval/ocr_dataset.py 另外從工作影像裁）。同一塊、同一寬度、同一個 focus 有 ETag（工作重跑、影像改變時跟著變）。"""
    pipe = _pipe(job_id)
    p = _params()

    def four(text: str, name: str) -> list[float]:
        try:
            out = [float(v) for v in text.split(",")]
        except ValueError:
            raise HTTPException(422, f"{name} 要是四個數字：x0,y0,x1,y1。")
        if len(out) != 4 or not all(math.isfinite(v) for v in out):
            raise HTTPException(422, f"{name} 要是四個數字：x0,y0,x1,y1。")
        return out

    vals = four(box, "box")
    fvals = four(focus, "focus") if focus else None
    x0, y0, x1, y1 = vals
    if x1 <= x0 or y1 <= y0:
        raise HTTPException(422, "box 的範圍是空的。")
    if n < 1:
        raise HTTPException(404, "沒有這一頁。")
    stamp, im = _working_image(pipe, n)
    W, H = im.size
    a = (max(0, int(math.floor(x0 * W))), max(0, int(math.floor(y0 * W))), min(W, int(math.ceil(x1 * W))), min(H, int(math.ceil(y1 * W))))
    if a[2] - a[0] < 2 or a[3] - a[1] < 2:
        raise HTTPException(422, "box 在頁面外面。")
    want = min(int(width or p["crop_width_default"]), int(p["crop_width_max"]), int(round((a[2] - a[0]) * float(p["crop_upscale_max"]))))
    want = max(16, want)
    dim = float(p["crop_dim_outside"]) if fvals else 0.0
    etag = '"' + hashlib.sha256(f"{stamp}|{a}|{want}|{fvals}|{dim}".encode("utf-8")).hexdigest()[:20] + '"'
    headers = {"Cache-Control": "private, no-cache", "ETag": etag}
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)
    crop = im.crop(a)
    if fvals and dim > 0:
        # 那一行在裁切圖裡的位置（像素）；範圍是空的或整張都是就不刷
        f = (max(0, int(math.floor(fvals[0] * W)) - a[0]), max(0, int(math.floor(fvals[1] * W)) - a[1]),
             min(crop.size[0], int(math.ceil(fvals[2] * W)) - a[0]), min(crop.size[1], int(math.ceil(fvals[3] * W)) - a[1]))
        if f[2] - f[0] >= 2 and f[3] - f[1] >= 2 and (f[2] - f[0], f[3] - f[1]) != crop.size:
            faded = Image.blend(crop, Image.new("RGB", crop.size, (255, 255, 255)), min(1.0, dim))
            faded.paste(crop.crop(f), (f[0], f[1]))
            crop = faded
    out_h = max(1, round(want * crop.size[1] / crop.size[0]))
    if (want, out_h) != crop.size:
        crop = crop.resize((want, out_h), Image.LANCZOS)
    buf = io.BytesIO()
    crop.save(buf, "JPEG", quality=int(p["crop_jpeg_quality"]), optimize=True)
    headers["X-Mortise-Crop"] = f"{want}x{out_h}"
    return Response(buf.getvalue(), media_type="image/jpeg", headers=headers)


# ====================================================================== 回答、復原、統計、套用


class AnswerIn(BaseModel):
    answer_id: str = Field(..., pattern=r"^[A-Za-z0-9_-]{1,64}$", description="前端產生的編號（重送同一個編號不會重複）")
    question_id: str = Field(..., pattern=r"^q-[0-9a-f]{12}$")
    answer: Literal["right", "wrong", "skip"]
    value: Optional[str] = Field(None, max_length=2000, description="選「錯」時的正確答案（文字題是正確的字；角色題是角色）；可以不給")


class LabelsIn(BaseModel):
    answers: list[AnswerIn] = Field(..., max_length=500)


class UndoIn(BaseModel):
    answer_id: Optional[str] = Field(None, pattern=r"^[A-Za-z0-9_-]{1,64}$", description="要復原的那一題；不給就是最後一題")


def _applied_keys(pipe) -> set[tuple]:
    from ..eval.feedback import label_correction_key

    return {label_correction_key(c.page_index, c.element_id, c.field, c.new_value) for c in pipe.corrections
            if getattr(c.source, "value", c.source) == "user"}


def _is_applied(a: dict[str, Any], applied: set[tuple]) -> bool:
    from ..eval.feedback import label_correction_key

    q = a.get("question") or {}
    v = a.get("value")
    if a.get("answer") != "wrong" or v is None or not str(v).strip():
        return False
    return label_correction_key(q.get("page_index"), q.get("element_id"), q.get("field"), v) in applied


def pending_corrections(labels: dict[str, Any], applied: set[tuple]) -> list[dict[str, Any]]:
    """還沒套用的修正，CorrectionIn 格式（POST /api/jobs/{id}/corrections 可以直接送）。同一題只留最後一次的答案。"""
    out = []
    for a in _answered(labels).values():
        q = a.get("question") or {}
        v = a.get("value")
        if a.get("answer") != "wrong" or v is None or not str(v).strip() or v == q.get("system_value") or _is_applied(a, applied):
            continue
        out.append({"field": q.get("field"), "value": v, "element_id": q.get("element_id"), "page": int(q.get("page_index") or 0) + 1})
    return out


def _server_calibration() -> dict[str, Any]:
    """這台伺服器上所有工作的快速檢查（文字題）累積了多少可以拿來校準的資料、還差多少。
    夠不夠看的是真的建一次校準表（feedback.calibration_from_labels，全部的答案依設計權重加權）：
    至少 calib_min_total 筆、對與錯各至少 calib_min_each 筆、至少兩個信心區間各有 calib_min_per_bin 筆。"""
    from ..eval.feedback import _p as feedback_params
    from ..eval.feedback import calibration_from_labels, labeling_summary

    rows = []
    root = Path(_jobs().root)
    for f in root.glob("*/labels/labels.json"):
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for a in _answered(data).values():
            q = a.get("question") or {}
            if a.get("answer") in ("right", "wrong") and q.get("field") == "text" and q.get("confidence") is not None:
                rows.append({"sample": f.parent.parent.name, "stage": 3, "field": "text", "system_confidence": q.get("confidence"),
                             "corrected": a.get("answer") == "wrong", "sampling": q.get("sampling")})
    s = labeling_summary(rows, 3, "text")
    tab = calibration_from_labels(rows, 3, "text")
    need = max(s["more_total"], s["more_right"], s["more_wrong"])
    if not tab.sufficient and need == 0:  # 筆數夠了，但信心值太集中（有效的信心區間不到兩個）：再答一些
        need = int(feedback_params(None)["calib_min_per_bin"])
    return {"field": "text", **s, "ready": bool(tab.sufficient), "ece": tab.ece, "more_answers": 0 if tab.sufficient else need}


def _summary(pipe, labels: dict[str, Any]) -> dict[str, Any]:
    applied = _applied_keys(pipe)
    last = _answered(labels)
    vals = list(last.values())
    pend = pending_corrections(labels, applied)
    undoable = next((a.get("answer_id") for a in reversed(labels.get("answers", [])) if not _is_applied(a, applied)), None)
    return {
        "answered": sum(1 for a in vals if a.get("answer") in ("right", "wrong")),
        "right": sum(1 for a in vals if a.get("answer") == "right"),
        "wrong": sum(1 for a in vals if a.get("answer") == "wrong"),
        "fixed": sum(1 for a in vals if a.get("answer") == "wrong" and a.get("value") not in (None, "") and a.get("value") != (a.get("question") or {}).get("system_value")),
        "skipped": sum(1 for a in vals if a.get("answer") == "skip"),
        "pending": pend,
        "applied": sum(1 for a in vals if _is_applied(a, applied)),
        "undoable": undoable,
        "consented": bool(pipe.state.get("allow_training", False)),
        "calibration": _server_calibration(),
    }


def _sync_dataset(job_id: str, pipe, labels: dict[str, Any]) -> None:
    """同意用於改善辨識的工作：把快速檢查的確認與標錯同步進回饋資料庫（快速檢查來的項目整批換新）。沒同意就什麼都不做。"""
    from ..eval.feedback import is_label_item, labels_feedback_items
    from ..pipeline.store import atomic_write_text

    jobs = _jobs()
    if not pipe.state.get("allow_training") or getattr(jobs, "feedback_root", None) is None:
        return
    path = jobs._to_dataset(job_id, {})  # 確保樣本檔與回饋檔存在（空的項目不加任何東西）
    if path is None or not Path(path).exists():
        return
    items = labels_feedback_items(labels, pipe.corrections)
    with _lock(pipe):
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        for key in ("confirmations", "issues"):
            data[key] = [x for x in data.get(key, []) if not is_label_item(x)] + items[key]
        if not data["issues"]:
            data.pop("issues")
        atomic_write_text(Path(path), json.dumps(data, ensure_ascii=False, indent=1, default=str))


@router.get("/api/jobs/{job_id}/labels")
def labels_summary(job_id: str) -> dict[str, Any]:
    """回答的統計：answered（對＋錯）、right、wrong、fixed（錯而且給了答案）、skipped、pending（還沒套用的修正，CorrectionIn 格式）、
    applied（已套用、鎖定的）、undoable（可以復原的最後一題的 answer_id）、consented、
    calibration（這台伺服器上快速檢查累積的文字題資料：rows、right、wrong、by_method、more_total 還差幾筆、more_right、more_wrong；
    ready 現在夠不夠建校準表、ece 加權後的校準誤差（不夠時是 null）、more_answers 大約還要答幾題——網頁的「再累積 N 筆」用這個）。"""
    pipe = _pipe(job_id)
    labels = _read(pipe)
    out = _summary(pipe, labels)
    _sync_dataset(job_id, pipe, labels)  # 套用後（修正單進了回饋庫）重新整理一次快速檢查的項目
    return out


@router.post("/api/jobs/{job_id}/labels")
def post_labels(job_id: str, body: LabelsIn) -> dict[str, Any]:
    """回答（可以一次送好幾筆）。每筆的結果：saved、duplicate（同一個 answer_id 已經收過）、replaced（同一題改答案）、
    locked（這一題的修正已經套用，不能改）、unknown_question（沒出過這題）、invalid（角色題的答案不是認得的角色）。"""
    pipe = _pipe(job_id)
    applied = _applied_keys(pipe)
    results = []
    with _lock(pipe):
        labels = _read(pipe)
        ids = {a.get("answer_id") for a in labels["answers"]}
        for it in body.answers:
            if it.answer_id in ids:
                results.append({"answer_id": it.answer_id, "status": "duplicate"})
                continue
            q = labels["served"].get(it.question_id)
            if q is None:
                results.append({"answer_id": it.answer_id, "status": "unknown_question"})
                continue
            value = it.value if it.answer == "wrong" else None
            if value is not None and q.get("field") == "role" and value not in ROLE_CHOICES:
                results.append({"answer_id": it.answer_id, "status": "invalid"})
                continue
            prev = [a for a in labels["answers"] if a.get("question_id") == it.question_id]
            if any(_is_applied(a, applied) for a in prev):
                results.append({"answer_id": it.answer_id, "status": "locked"})
                continue
            labels["answers"] = [a for a in labels["answers"] if a.get("question_id") != it.question_id]
            labels["answers"].append({"answer_id": it.answer_id, "question_id": it.question_id, "answer": it.answer, "value": value,
                                      "at": time.time(), "question": q})
            ids.add(it.answer_id)
            results.append({"answer_id": it.answer_id, "status": "replaced" if prev else "saved"})
        _write(pipe, labels)
    _sync_dataset(job_id, pipe, labels)
    return {"results": results, "summary": _summary(pipe, labels)}


@router.post("/api/jobs/{job_id}/labels/undo")
def undo_label(job_id: str, body: Optional[UndoIn] = None) -> dict[str, Any]:
    """復原一題：拿掉那一筆回答，回傳它與那一題（含裁切圖網址，前端可以直接再問一次）。
    已經套用的修正（在工作的修正單裡）不能復原：回 409。沒有可以復原的回答時 undone 為 null。"""
    pipe = _pipe(job_id)
    applied = _applied_keys(pipe)
    with _lock(pipe):
        labels = _read(pipe)
        answers = labels["answers"]
        target = None
        if body is not None and body.answer_id:
            target = next((a for a in answers if a.get("answer_id") == body.answer_id), None)
        elif answers:
            target = answers[-1]
        if target is None:
            return {"undone": None, "question": None, "summary": _summary(pipe, labels)}
        if _is_applied(target, applied):
            raise HTTPException(409, "這一題的修正已經套用（鎖定），不能復原。")
        labels["answers"] = [a for a in answers if a is not target]
        _write(pipe, labels)
    _sync_dataset(job_id, pipe, labels)
    q = dict(target.get("question") or {})
    if q.get("box"):
        q["image"] = crop_url(job_id, int(q.get("page") or 1), q["box"], int(_params()["crop_width_default"]), q.get("focus"))
    q.pop("served_at", None)
    return {"undone": {k: v for k, v in target.items() if k != "question"}, "question": q or None, "summary": _summary(pipe, labels)}


@router.post("/api/jobs/{job_id}/labels/apply", status_code=202)
def apply_labels(job_id: str) -> dict[str, Any]:
    """一次套用所有還沒套用的修正（與 POST /api/jobs/{id}/corrections 送同一批相同：信心值 1.0、從受影響的階段重跑、之後重跑不覆蓋）。
    沒有要套用的就不重跑。回傳 {"applied": 筆數, "status": 工作狀態}。"""
    from ..pipeline.runner import user_correction
    from . import app as appmod

    pipe = _pipe(job_id)
    labels = _read(pipe)
    pend = pending_corrections(labels, _applied_keys(pipe))
    if not pend:
        return {"applied": 0, "status": _jobs().status(job_id)}
    existing = len(pipe.corrections)
    cors = []
    for i, it in enumerate(pend):
        stage = appmod.FIELD_STAGE[it["field"]]
        if it["field"] == "text" and it["element_id"] and "-t-" in it["element_id"]:
            stage = 3
        cors.append(user_correction(stage, it["field"], it["value"], it["element_id"], it["page"] - 1, n=existing + i))
    _jobs().add_corrections(job_id, cors)
    return {"applied": len(cors), "status": _jobs().status(job_id)}
