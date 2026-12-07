"""快速檢查（快速標註）的 API（掛在 app.py：app.include_router(labeling_router)）。

系統挑出最沒把握的地方，一題一題給使用者判斷「對／錯」（錯的可以順手打正確的字），變成信心值校準與文字辨識的訓練資料。

    GET  /api/jobs/{id}/label-queue?limit=20     要問的題目（見 queue 的說明）
    GET  /api/jobs/{id}/pages/{n}/crop?box=x0,y0,x1,y1&width=720[&focus=x0,y0,x1,y1]   原圖（攤平後的工作影像）上的一塊，JPEG；
                                                 有 focus 時那一塊以外的地方刷淡（讓人一眼看出問的是哪一行）
    POST /api/jobs/{id}/labels                   回答（一次可以送好幾筆；同一個 answer_id 重送不會重複）
    POST /api/jobs/{id}/labels/undo              復原一題（指定 answer_id，或最後一題）；已經套用的修正不能復原
    GET  /api/jobs/{id}/labels                   回答的統計、還沒套用的修正（CorrectionIn 格式）、對不到的修正、還差幾筆可以校準信心值
    POST /api/jobs/{id}/labels/apply             一次套用所有還沒套用的修正（從③重跑）。網頁也用這個（不自己把清單送 /corrections）：
                                                 伺服器在鎖裡算「還沒套用的」，兩個視窗（或手機加電腦）都按「套用」也只會套用一次

題目（label-queue 的 questions，每題）：
    id、kind（text_line：③的文字行；table_cell：表格裡的字（也是③的文字行）；role：④的段落角色）、page（從 1 起算）、
    element_id、field（text 或 role）、target_stage（3 或 4）、image（裁切圖網址，前端可以加 &width=）、box（裁切範圍，頁寬為 1 的相對單位）、
    focus（文字題：那一行本身的範圍，單位同 box；裁切圖上這個範圍以外會刷淡。角色題是 null）、
    system_value（系統的答案）、confidence（系統的信心值）、choices（role 題的選項）、
    reason（為什麼挑這題：{"code": "low_confidence", "rank", "of"} 或 {"code": "random_check", "stratum"}）、
    sampling（抽題方式與機率，見 mortise/eval/feedback.py 開頭「五」）。
    伺服器另外在題目快照裡記 anchor（那一塊在原圖上的位置與當時的字，見「重新對位」），不送給網頁。

怎麼挑題（DEFAULT_PARAMS）：
    每次 limit 題裡，random_share（30%）是「依信心區間分層隨機抽」的，其餘 70% 是「最沒把握的」（信心值最低的先出）。
    為什麼混：只挑低信心的題目，信心值校準會只看到低信心區間（高信心區間沒有樣本、只能外插），所以每個信心區間都要隨機抽一些；
    但使用者的時間有限，大部分題目還是給最可能錯的地方（最有機會改到錯字，也是文字辨識最需要的訓練資料）。
    分層：題目依種類（文字、角色）與信心區間（strata_cuts：0.5、0.7、0.85、0.95）分層；每一層的題目依一個固定的隨機數 u
    （由工作編號與題目編號算出，每次都一樣）排成隨機順序，分層抽題就是「依序取下一題」。
    sampling 的 inclusion_probability 記的是（位置 + 1）÷ 層的大小：「抽到這一題時，這一層已經抽走的比例」，不是這一題的抽中機率，
    不要直接拿 1 ÷ 它當權重（同一層先抽到的題目權重會變大）。權重一律用 feedback.label_design_weights（事後依實際答了幾題算）。
    名額先依種類分（文字 80%、角色 20%），同一種類裡「目前抽得最少的層」先抽（各信心區間的樣本數盡量一樣多）。
    最沒把握的：依 1 − 信心值排序；角色題最多佔 role_uncertain_share（文字題不夠時不限）。出題順序是文字題在前、角色題在後
    （各自由最沒把握的開始）：讀字是最主要的事，角色的信心值又常常整批一樣低，不讓它們佔掉開頭。
    兩種抽法的題目交錯出現（使用者中途停下時兩種都有）。已經回答（含跳過）的、已經被使用者修正的元素不再出題。

回答怎麼存：工作目錄 labels/labels.json（隨工作在保留期限後刪除）。每筆回答帶著當時的題目（系統值與信心值快照、抽題方式）。
    轉成回饋格式（mortise.feedback/1）的方法在 mortise/eval/feedback.py 的 labels_feedback_items：
    「對」→ confirmation；「錯」→ issue（correct = false，附快照）；打了正確的字 → 使用者修正單（信心值 1.0）。
    修正不會每題都重跑：使用者按「套用修正」時一次送出（從③重跑）；套用後就是一般的使用者修正，鎖定、之後重跑不會被覆蓋
    （連改紙張大小、拉四角從②重跑也一樣，見「重新對位」），這一題也不能再復原。
隱私：只有上傳時勾了「用我的檔案幫忙改善辨識」的工作，確認、標錯與還沒套用的改字才同步進回饋資料庫（工作目錄/_feedback/samples/ 的
    .feedback.json，快速檢查來的項目每次整批換新，所以復原、重送都不會留下多的；讀改寫走 api/jobs.py 的 update_dataset，和一般的修正
    共用同一把鎖）；套用的修正走一般修正的路（api/jobs.py 的 record_corrections）。
    沒勾的工作，資料只留在工作目錄（30 天後隨工作刪除），也不算進「再累積 N 筆就可以校正」（calibrate 讀的是回饋庫）。
    要從「檔案」選單匯出的回饋包帶走，要 feedback_api.py 的匯出呼叫 feedback.add_job_labels（待接上）。

重新對位（②重跑後，使用者的修正與回答仍然指得到原來那一行）：
    為什麼：元素編號由位置算出（artifacts/common.py 的 make_element_id）。改了紙張大小或拉了四角，②重跑、工作影像變了，③④的元素
    位置跟著變，編號就全部換掉：修正單指的編號不見了，改好的字從輸出消失（審查 2026-12-06 量到：A4 尺寸修正或四角各拉 2 像素之後，
    已套用的 2 筆修正都不見了，已答的題目全部對不上、同一行會被重問）。
    1. 錨點：送出修正單時（api/jobs.py 的 add_corrections，重跑之前，工作不在處理中時），記下每張使用者修正指到的元素「在原圖上的位置」
       與「當時的字」（工作目錄 anchors.json；每個元素只記第一次）。快速檢查出題時，題目快照也帶同樣的錨點。
       位置記成頁面相對座標的外框＋當時的頁面幾何（來源→頁面的矩陣、攤平對應圖），用的時候換算回原圖（照片的像素、PDF 的 pt）：
       原圖不會變，所以不論之後四角怎麼拉、尺寸怎麼改，都在同一個座標系裡比。
    2. 對位（reanchor_artifact，由 api/jobs.py 的 JobPipeline 在③④真的重算時呼叫）：修正單指的編號在新的產物裡找不到時，在同一頁找
       「原圖上位置重疊、字也像」的元素（_match），把它的編號改回修正單指的那個編號，再照該階段自己的方法套用修正
       （③：s3_recognize._apply_corrections；④：s4_structure._apply_corrections）。編號改回來之後，修正單、快速檢查的回答、
       其他階段指到它的修正（例如⑤的段落）都照常對得上，題目也不會重問。只動使用者修正過的元素，其他元素照新的編號。
    3. 對不到的（那一塊被裁掉、字完全不一樣）：不硬套。/labels 的 orphaned 列出來（網頁顯示「N 筆改好的字對不到了」），
       那幾題解鎖（可以復原、重答）。
    沒有修正單的回答（「對」「錯」）不動流水線：出題時用題目快照裡的錨點對到現在的元素（_remap），已經答過的就不再問。

已知限制：
- 只問③的文字行與④的段落角色；照片的紙張大小由結果卡片的尺寸按鈕確認（「對」要送尺寸修正單，校準時會被算成「被修正」，所以不放進這裡）。
- 原生 PDF 的文字是精確擷取的（信心值 1.0），不出文字題，只有角色題。
- 抽到的機率依出題當時的層大小計算；「跳過」與使用者先在別處改過的元素視為與對錯無關的缺漏（見 feedback.py「五」）。
- 重新對位：這個功能上線前就已經對不到的修正（錨點沒記到）只能列為對不到；工作在處理中時送的修正不記錨點（產物可能新舊混在一起）；
  攤平（彎曲的紙）的對應圖換算回原圖有幾個像素的誤差，重疊門檻有留餘地。②重跑後「對」的行沒有修正單，編號會變，
  文字辨識訓練資料（ocr_dataset）找不到那幾行就不收（記下原因，不會收錯）。
"""

from __future__ import annotations

import difflib
import hashlib
import io
import json
import math
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Literal, Optional

import numpy as np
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
    "crop_box_limit": 100.0,  # （初始值）裁切範圍的數字上限（頁寬為 1 的相對單位，絕對值）：頁面座標在 0 到長寬比之間，長條收據的長寬比也在 15 以內；超過的一律當成不合理的請求（422），避免 1e308 這類數字換算像素時溢位（審查 2026-12-06 量到 500）
    # 重新對位（見開頭「重新對位」）：舊元素（錨點）與新元素在原圖上的外框重疊比例（IoU）、字的相似度（0 到 1）、中心距離（以舊元素的高為單位）
    "anchor_min_iou": 0.3,  # （初始值）重疊至少這麼多，字也夠像（anchor_min_text）才算同一個。依據：合成照片改 A4 尺寸、四角各拉 2 像素後，同一行的 IoU 0.8 以上；相鄰兩行的 IoU 是 0
    "anchor_min_text": 0.5,  # （初始值）字的相似度門檻（difflib 的 ratio，去掉空白）：同一行重新辨識通常 0.8 以上；錨點的字是「系統當時讀到的」，使用者改過的字不拿來比
    "anchor_near": 0.5,  # （初始值）中心距離在這個範圍內（舊元素的高的倍數）、字也夠像，重疊少也算。依據：表格裡很短的數字（例如「1,480」）重新辨識後外框寬窄差很多，合成照片量到同一格的 IoU 只有 0.18 到 0.23，但中心只差 0.1 到 0.3 個行高；相鄰的行、相鄰的格中心至少差 1 個行高
    "anchor_iou_alone": 0.6,  # （初始值）重疊到這個程度，字不像也算（例如重新辨識讀成不一樣的字）
    "anchor_text_alone": 0.9,  # （初始值）字幾乎一樣、而且中心在 anchor_max_dist 個行高以內，沒有重疊也算（攤平的對應圖換算有誤差時）
    "anchor_max_dist": 3.0,  # （初始值）中心距離上限（舊元素的高的倍數）
    "calib_noisy_below": 200,  # （初始值）快速檢查的標註少於這個筆數時，提醒「校準表雜訊大」（筆）。依據：審查的合成模擬（2026-12-06）只有 5 份工作、100 筆時，加權的校準誤差 0.108，比不加權的 0.075 還雜；20 份、約 400 筆時加權 0.023
}

ROLE_CHOICES = ["title", "subtitle", "body", "caption", "header", "footer", "page_number", "footnote"]
ANCHORS_FILE = "anchors.json"  # 工作目錄裡：使用者修正指到的元素的錨點（見開頭「重新對位」；隨工作在保留期限後刪除）
ANCHORS_SCHEMA = "mortise.anchors/1"


def _jobs():
    """app.py 的工作管理員（呼叫時才取：測試會 reload app 模組）。"""
    from . import app as appmod

    return appmod.JOBS


def _params() -> dict[str, Any]:
    from . import app as appmod

    p = dict(DEFAULT_PARAMS)
    try:
        p.update(appmod.CFG.section("labeling") or {})
    except Exception:  # noqa: BLE001 —— 設定檔沒有 [labeling] 這一節
        pass
    return p


def _pipe(job_id: str):
    try:
        return _jobs().pipeline(job_id)
    except KeyError:
        raise HTTPException(404, "找不到這份工作（可能已過保留期限而刪除）。")


def _is_user(c: Any) -> bool:
    return getattr(c.source, "value", c.source) == "user"


# ====================================================================== 回答的存放（工作目錄 labels/labels.json）

_LOCKS: dict[str, threading.RLock] = {}
_LOCKS_GUARD = threading.Lock()


def _lock(pipe) -> threading.RLock:
    key = str(Path(pipe.dir).resolve())
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(key, threading.RLock())


def _read(pipe) -> dict[str, Any]:
    from ..eval.feedback import LABELS_SCHEMA, job_labels

    data = job_labels(pipe.dir)
    data.setdefault("schema", LABELS_SCHEMA)
    data.setdefault("served", {})
    data.setdefault("answers", [])
    return data


def _write(pipe, data: dict[str, Any]) -> None:
    """寫 labels/labels.json（呼叫的人拿著這份工作的鎖）。工作已經被刪除（回答寫到一半時使用者刪了工作）就不寫：
    不用 parents=True 建目錄、先確認 job.json 還在，免得在刪掉的工作目錄裡重新長出 labels/（過期清理不會刪沒有 job.json 的目錄）。"""
    from ..eval.feedback import LABELS_FILE
    from ..pipeline.store import atomic_write_text

    job_dir = Path(pipe.dir)
    gone = HTTPException(404, "找不到這份工作（可能已過保留期限而刪除）。")
    if not (job_dir / "job.json").exists():
        raise gone
    path = job_dir / LABELS_FILE
    try:
        path.parent.mkdir(exist_ok=True)
        atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=1, default=str))
    except FileNotFoundError:
        raise gone
    if not (job_dir / "job.json").exists():  # 寫的同時被刪除：把剛寫的收掉
        path.unlink(missing_ok=True)
        try:
            path.parent.rmdir()
        except OSError:
            pass
        raise gone


# ====================================================================== 候選題目

_ART: dict[tuple, Any] = {}
_ART_LOCK = threading.Lock()


@dataclass
class _Arts:
    key: tuple
    specs: list
    elements: list
    layout: Any


def _arts(pipe) -> _Arts:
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
    out = _Arts(key, [st.load(f"s2/{t}", PageSpec) for t in tags], [st.load(f"s3/{t}", ElementList) for t in tags], st.load("s4/layout", Layout))
    with _ART_LOCK:
        _ART[key] = out
        while len(_ART) > 4:
            _ART.pop(next(iter(_ART)))
    return out


def _artifacts(pipe):
    """（舊的呼叫方式）回傳（頁面、元素、版面）。"""
    a = _arts(pipe)
    return a.specs, a.elements, a.layout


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
    bbox: Optional[tuple[float, float, float, float]] = None  # 元素本身的外框（錨點用；相對單位）
    anchor_text: Optional[str] = None  # 元素當時的字（錨點用；角色題是段落裡各行的字）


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
        if not _is_user(c) or not c.element_id:
            continue
        out.add((c.page_index or 0, c.element_id, c.field))
    return out


def candidates(pipe, job_id: str, params: Optional[dict] = None) -> list[Cand]:
    """這份工作所有可以出的題目（還沒排除已經回答的）。"""
    p = params or _params()
    a = _arts(pipe)
    specs, elements, layout = a.specs, a.elements, a.layout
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
        line_text = {t.id: t.text for t in el.texts}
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
            fb = (float(b[0]), float(b[1]), float(b[2]), float(b[3]))
            out.append(Cand(question_id("text", pi, line.id, "text"), kind, "text", pi, line.id, "text", 3, text, float(line.text_confidence),
                            _pad_box(b, p["crop_pad_x_em"] * h, p["crop_pad_y_em"] * h, aspect), focus=fb, bbox=fb, anchor_text=text))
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
                            _pad_box(b, p["crop_pad_par"], p["crop_pad_par"], aspect), bbox=(float(b[0]), float(b[1]), float(b[2]), float(b[3])),
                            anchor_text=" ".join(line_text.get(lid, "") for lid in par.line_ids)))
    cuts = list(p["strata_cuts"])
    for c in out:
        c.u = _u01(job_id, c.id)
        c.stratum = _stratum(c.group, c.confidence, cuts)
    return out


# ====================================================================== 重新對位（說明見開頭「重新對位」）


def _anchor_kind(eid: Optional[str]) -> Optional[str]:
    """元素編號的種類（p001-t-…：文字行 t；p001-par-…：段落 par；p001-box-…：文字框 box）；其他種類不對位。"""
    parts = str(eid or "").split("-")
    return parts[1] if len(parts) == 3 and parts[1] in ("t", "par", "box") else None


def _page_of(eid: Optional[str], fallback: Optional[int] = None) -> Optional[int]:
    """元素編號開頭的頁碼（p001 → 0）；認不得就用 fallback。"""
    head = str(eid or "").split("-")[0]
    if len(head) >= 2 and head[0] == "p" and head[1:].isdigit():
        return int(head[1:]) - 1
    return fallback


def _geom(spec) -> dict[str, Any]:
    """一頁的頁面幾何（錨點用）：來源→頁面的矩陣、工作影像大小、攤平對應圖（有的話）。"""
    dm = spec.dewarp_map.model_dump(mode="json") if getattr(spec, "dewarp_map", None) is not None else None
    return {"source_to_page": [float(v) for v in spec.source_to_page], "working_image_size": [int(v) for v in spec.working_image_size], "dewarp_map": dm}


_SRC_FN: dict[str, Any] = {}
_SRC_LOCK = threading.Lock()


def _to_source_fn(geom: dict[str, Any], store):
    """頁面相對座標（頁寬為 1）→ 原圖座標（照片的像素、PDF 的 pt）的函數。有攤平對應圖就在圖上取樣（eval/runner.py 的
    _working_to_photo，與評測對回原圖的算法相同），否則用來源→頁面矩陣的反矩陣。對應圖讀一次要一點時間：依幾何留在記憶體（最多 3 個）。"""
    key = str(store.root) + "|" + json.dumps(geom, sort_keys=True)
    with _SRC_LOCK:
        hit = _SRC_FN.get(key)
    if hit is not None:
        return hit
    hinv = np.linalg.inv(np.asarray(geom["source_to_page"], dtype=np.float64).reshape(3, 3))
    fn = None
    dm = geom.get("dewarp_map")
    if dm:
        try:
            from types import SimpleNamespace

            from ..eval.runner import _working_to_photo

            ref = SimpleNamespace(**dm)
            if store.blob_path(ref).exists():
                fn = _working_to_photo(SimpleNamespace(source_to_page=geom["source_to_page"], working_image_size=tuple(geom["working_image_size"]), dewarp_map=ref), store)
        except Exception:  # noqa: BLE001 —— 對應圖讀不出來：退回矩陣（誤差大一點，重疊門檻有留餘地）
            fn = None
    if fn is None:

        def fn(pts: np.ndarray) -> np.ndarray:
            h = np.hstack([np.asarray(pts, np.float64).reshape(-1, 2), np.ones((len(pts), 1))]) @ hinv.T
            return h[:, :2] / h[:, 2:3]
    with _SRC_LOCK:
        _SRC_FN[key] = fn
        while len(_SRC_FN) > 3:
            _SRC_FN.pop(next(iter(_SRC_FN)))
    return fn


def _src_boxes(fn, boxes: list[tuple[float, float, float, float]]) -> list[tuple[float, float, float, float]]:
    """頁面相對座標的外框 → 原圖座標的外框（四個角換算後取最小、最大）。"""
    if not boxes:
        return []
    pts = np.array([[[b[0], b[1]], [b[2], b[1]], [b[2], b[3]], [b[0], b[3]]] for b in boxes], np.float64).reshape(-1, 2)
    q = np.asarray(fn(pts), np.float64).reshape(-1, 4, 2)
    return [(float(r[:, 0].min()), float(r[:, 1].min()), float(r[:, 0].max()), float(r[:, 1].max())) for r in q]


def _frac_box(b: Iterable[float], aspect: float) -> tuple[float, float, float, float]:
    """沒有頁面幾何的舊資料：退回「頁面的比例位置」（x ÷ 頁寬、y ÷ 頁高）。"""
    x0, y0, x1, y1 = (float(v) for v in b)
    a = max(1e-6, float(aspect))
    return (x0, y0 / a, x1, y1 / a)


def _norm(s: Any) -> str:
    return "".join(str(s or "").split())


def _sim(a: Any, b: Any) -> float:
    x, y = _norm(a), _norm(b)
    if not x or not y:
        return 0.0
    return difflib.SequenceMatcher(None, x, y, autojunk=False).ratio()


def _iou(a: tuple, b: tuple) -> float:
    ix = min(a[2], b[2]) - max(a[0], b[0])
    iy = min(a[3], b[3]) - max(a[1], b[1])
    if ix <= 0 or iy <= 0:
        return 0.0
    inter = ix * iy
    return inter / max(1e-12, (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter)


def _match(anchors: list[tuple[Any, tuple, Any]], cands: list[tuple[str, tuple, Any]], p: Optional[dict] = None) -> dict[Any, str]:
    """錨點（鍵、原圖外框、當時的字）對到新元素（編號、原圖外框、字）：重疊夠（或中心很近）、字也像，或重疊很多，或字幾乎一樣而且不遠，才算。
    分數 = 重疊比例 + 字的相似度 − 0.05 × 中心距離（行高為單位），由高到低一對一配（一個新元素只給一個錨點）。
    錨點的字可以給好幾個（tuple／list：系統當時讀的字、使用者改成的字），取最像的那個——新元素可能已經套用了使用者的字。"""
    p = p or DEFAULT_PARAMS
    pairs = []
    for ak, ab, at in anchors:
        ah = max(1e-9, ab[3] - ab[1])
        acx, acy = (ab[0] + ab[2]) / 2, (ab[1] + ab[3]) / 2
        for ce, cb, ct in cands:
            d = math.hypot((cb[0] + cb[2]) / 2 - acx, (cb[1] + cb[3]) / 2 - acy) / ah
            iou = _iou(ab, cb)
            if iou <= 0 and d > float(p["anchor_max_dist"]):
                continue
            s = max((_sim(t, ct) for t in at), default=0.0) if isinstance(at, (tuple, list)) else _sim(at, ct)
            ok = ((iou >= float(p["anchor_min_iou"]) or d <= float(p["anchor_near"])) and s >= float(p["anchor_min_text"])) \
                or iou >= float(p["anchor_iou_alone"]) or (s >= float(p["anchor_text_alone"]) and d <= float(p["anchor_max_dist"]))
            if ok:
                pairs.append((iou + s - 0.05 * d, str(ak), ak, ce))
    pairs.sort(key=lambda t: (-t[0], t[1], t[3]))
    out: dict[Any, str] = {}
    used: set[str] = set()
    for _, _, ak, ce in pairs:
        if ak in out or ce in used:
            continue
        out[ak] = ce
        used.add(ce)
    return out


_ANCHOR_LOCK = threading.Lock()


def _read_anchors(job_dir: Path) -> dict[str, Any]:
    try:
        data = json.loads((Path(job_dir) / ANCHORS_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict) or not isinstance(data.get("elements"), dict):
        data = {"schema": ANCHORS_SCHEMA, "elements": {}}
    return data


def _element_index(store, page: int) -> Optional[dict[str, Any]]:
    """一頁的元素（錨點用）：{"spec", "items": {編號: (種類, 外框, 字)}}；產物不齊就回 None。"""
    from ..artifacts import ElementList, PageLayout, PageSpec

    tag = f"page-{page + 1:03d}"
    if not store.has(f"s2/{tag}") or not store.has(f"s3/{tag}"):
        return None
    spec = store.load(f"s2/{tag}", PageSpec)
    el = store.load(f"s3/{tag}", ElementList)
    items: dict[str, tuple[str, tuple, str]] = {}
    texts = {t.id: t.text for t in el.texts}
    for t in el.texts:
        if not t.hidden:
            items[t.id] = ("t", tuple(float(v) for v in t.quad.bbox), t.text)
    if store.has(f"s4/{tag}"):
        lay = store.load(f"s4/{tag}", PageLayout)
        ptext = {}
        for par in lay.paragraphs:
            ptext[par.id] = " ".join(texts.get(lid, "") for lid in par.line_ids)
            items[par.id] = ("par", tuple(float(v) for v in par.quad.bbox), ptext[par.id])
        for tb in lay.text_boxes:
            items[tb.id] = ("box", tuple(float(v) for v in tb.quad.bbox), " ".join(ptext.get(pid, "") for pid in tb.paragraph_ids))
    return {"spec": spec, "items": items}


def capture_anchors(pipe, new: Iterable[Any] = ()) -> int:
    """記下使用者修正指到的元素在原圖上的位置與當時的字（錨點，存在工作目錄 anchors.json），之後②重跑、元素編號變了，③④還找得到它
    （reanchor_artifact）。在送出修正單時、流水線重跑之前呼叫（api/jobs.py 的 add_corrections，工作不在處理中時）：新的修正單，
    以及還沒有錨點的舊修正單（補記；這個功能上線前套用的修正，在下一次送修正時補上）。元素找不到（例如工作還沒處理到這一步）就不記。
    每個元素只記第一次：之後的位置都經由原圖座標換算，不必更新。當時的字：這一行已經套用過使用者的字時，用修正單快照裡系統當時讀到的字
    （feedback/corrections.jsonl）。回傳這次新記的錨點數。任何錯誤都不往外丟（記不到只是之後對不回來，不能擋住修正）。"""
    try:
        from ..eval.feedback import correction_snapshots

        cors = [c for c in list(pipe.corrections) + list(new) if _is_user(c) and _anchor_kind(c.element_id)]
        if not cors:
            return 0
        with _ANCHOR_LOCK:
            data = _read_anchors(pipe.dir)
            have = data["elements"]
            need: dict[tuple[int, str], list] = {}
            for c in cors:
                if c.element_id in have:
                    continue
                page = _page_of(c.element_id, c.page_index)
                if page is not None:
                    need.setdefault((page, c.element_id), []).append(c)
            if not need:
                return 0
            snaps = correction_snapshots(Path(pipe.dir) / "feedback")
            pages: dict[int, Optional[dict]] = {}
            added = 0
            for (page, eid), cs in need.items():
                if page not in pages:
                    pages[page] = _element_index(pipe.store, page)
                idx = pages[page]
                if idx is None or eid not in idx["items"]:
                    continue
                kind, box, text = idx["items"][eid]
                for c in cs:
                    snap = snaps.get(c.id) or {}
                    if c.field == "text" and str(c.new_value) == text and isinstance(snap.get("system_value"), str):
                        text = snap["system_value"]  # 這一行顯示的已經是使用者的字：用系統當時讀到的
                have[eid] = {"kind": kind, "page_index": page, "element_id": eid, "box": [round(v, 6) for v in box], "text": text,
                             "geom": _geom(idx["spec"]), "at": time.time()}
                added += 1
            if added:
                from ..pipeline.store import atomic_write_text

                data["schema"] = ANCHORS_SCHEMA
                atomic_write_text(Path(pipe.dir) / ANCHORS_FILE, json.dumps(data, ensure_ascii=False, indent=1))
            return added
    except Exception:  # noqa: BLE001
        return 0


def _rename_ids(obj: Any, rename: dict[str, str]) -> Any:
    """把產物（JSON）裡所有「剛好等於某個編號」的字串換成新的編號（元素本身的 id，以及別處指到它的地方，例如段落的 line_ids）。"""
    if isinstance(obj, str):
        return rename.get(obj, obj)
    if isinstance(obj, list):
        return [_rename_ids(v, rename) for v in obj]
    if isinstance(obj, dict):
        return {k: _rename_ids(v, rename) for k, v in obj.items()}
    return obj


def reanchor_artifact(pipe, stage: int, page: int, art: Any) -> Any:
    """③（ElementList）或④的一頁（PageLayout）剛算好時呼叫（api/jobs.py 的 JobPipeline）：使用者修正指到、但在新產物裡找不到的元素，
    用錨點找回來（_match），編號改回修正單指的編號，再照該階段的方法套用這幾張修正單。對不到的不動。任何錯誤都回原本的產物
    （對位是補救，不能讓處理失敗；對不到的修正在 /labels 列出來）。"""
    try:
        return _reanchor(pipe, stage, page, art)
    except Exception:  # noqa: BLE001
        return art


def _reanchor(pipe, stage: int, page: int, art: Any) -> Any:
    from ..artifacts import ElementList, PageSpec

    kinds = ("t",) if stage == 3 else ("par", "box")
    cors = [c for c in pipe.corrections if _is_user(c) and _anchor_kind(c.element_id) in kinds and _page_of(c.element_id, c.page_index) == page]
    if not cors:
        return art
    if stage == 3:
        present = {t.id for t in art.texts}
    else:
        present = {p.id for p in art.paragraphs} | {b.id for b in art.text_boxes}
    anchors = _read_anchors(pipe.dir)["elements"]
    lost = sorted({c.element_id for c in cors if c.element_id not in present and c.element_id in anchors})
    if not lost:
        return art
    store = pipe.store
    tag = f"page-{page + 1:03d}"
    spec = store.load(f"s2/{tag}", PageSpec)
    fn_new = _to_source_fn(_geom(spec), store)
    direct = {c.element_id for c in cors if c.element_id in present}  # 別的修正正指著的元素：不拿來給對不到的修正
    p = _params()
    if stage == 3:
        pool = [(t.id, tuple(float(v) for v in t.quad.bbox), t.text, "t") for t in art.texts if not t.hidden and t.id not in direct]
    else:
        texts = {t.id: t.text for t in store.load(f"s3/{tag}", ElementList).texts} if store.has(f"s3/{tag}") else {}
        ptext = {par.id: " ".join(texts.get(lid, "") for lid in par.line_ids) for par in art.paragraphs}
        pool = [(par.id, tuple(float(v) for v in par.quad.bbox), ptext[par.id], "par") for par in art.paragraphs if par.id not in direct]
        pool += [(tb.id, tuple(float(v) for v in tb.quad.bbox), " ".join(ptext.get(pid, "") for pid in tb.paragraph_ids), "box")
                 for tb in art.text_boxes if tb.id not in direct]
    found: dict[str, str] = {}
    for kind in kinds:
        ks = [eid for eid in lost if anchors[eid].get("kind") == kind]
        cs = [x for x in pool if x[3] == kind]
        if not ks or not cs:
            continue
        cand_src = _src_boxes(fn_new, [x[1] for x in cs])
        anc = []
        for eid in ks:
            a = anchors[eid]
            alts = [a.get("text", "")] + [str(c.new_value) for c in cors if c.element_id == eid and c.field == "text" and isinstance(c.new_value, str)]
            anc.append((eid, _src_boxes(_to_source_fn(a["geom"], store), [tuple(a["box"])])[0], tuple(alts)))
        found.update(_match(anc, [(x[0], b, x[2]) for x, b in zip(cs, cand_src)], p))
    if not found:
        return art
    rename = {new: old for old, new in found.items()}
    art2 = type(art).model_validate(_rename_ids(art.model_dump(mode="json"), rename))
    redo = [c for c in cors if c.element_id in found and c.target_stage == stage]
    if redo:
        if stage == 3:
            from ..stages.s3_recognize import _apply_corrections
        else:
            from ..stages.s4_structure import _apply_corrections
        art2 = _apply_corrections(art2, redo)
    note = f"重新對位：使用者修正過的 {len(found)} 個元素在頁面重新處理後換了位置，已依原圖上的位置與字對回原來的編號（{', '.join(sorted(found))}）。"
    return art2.model_copy(update={"notes": list(art2.notes) + [note]})


def _present(a: _Arts) -> set[tuple[int, str]]:
    out: set[tuple[int, str]] = set()
    for el in a.elements:
        out |= {(el.page_index, t.id) for t in el.texts}
    for pl in a.layout.pages:
        out |= {(pl.page_index, p.id) for p in pl.paragraphs} | {(pl.page_index, b.id) for b in pl.text_boxes}
    return out


_REMAP: dict[tuple, dict] = {}
_REMAP_LOCK = threading.Lock()


def _remap(pipe, a: _Arts, answers: list[dict[str, Any]], present: set[tuple[int, str]]) -> dict[tuple[int, str], str]:
    """回答指的元素在現在的產物裡找不到（②重跑後編號變了）：用題目快照的錨點對到現在的元素。回傳（頁、舊編號）→ 新編號。
    舊的題目快照沒有錨點（這個功能上線前出的題）：退回頁面的比例位置（x ÷ 頁寬、y ÷ 頁高）＋字比對。"""
    lost: dict[tuple[int, str], dict[str, Any]] = {}
    vals: dict[tuple[int, str], list[str]] = {}  # 使用者改成的字：這一行可能已經套用了使用者的字，也拿來比
    for ans in answers:
        q = ans.get("question") or {}
        page, eid = q.get("page_index"), q.get("element_id")
        if page is None or not eid or (int(page), eid) in present:
            continue
        lost[(int(page), str(eid))] = q
        if ans.get("answer") == "wrong" and q.get("field") == "text" and isinstance(ans.get("value"), str):
            vals.setdefault((int(page), str(eid)), []).append(ans["value"])
    if not lost:
        return {}
    sig = json.dumps([[k, q.get("anchor"), q.get("focus") or q.get("box"), vals.get(k)] for k, q in sorted(lost.items())], ensure_ascii=False, sort_keys=True, default=str)
    ckey = (a.key, hashlib.sha1(sig.encode("utf-8")).hexdigest())
    with _REMAP_LOCK:
        hit = _REMAP.get(ckey)
    if hit is not None:
        return hit
    p = _params()
    store = pipe.store
    out: dict[tuple[int, str], str] = {}
    by_page: dict[int, list[tuple[str, dict]]] = {}
    for (page, eid), q in lost.items():
        by_page.setdefault(page, []).append((eid, q))
    for page, items in by_page.items():
        if page >= len(a.specs):
            continue
        spec = a.specs[page]
        el = next((e for e in a.elements if e.page_index == page), None)
        lay = next((pl for pl in a.layout.pages if pl.page_index == page), None)
        if el is None:
            continue
        aspect = float(spec.working_image_size[1]) / max(1.0, float(spec.working_image_size[0]))
        texts = {t.id: t.text for t in el.texts}
        pools = {"t": [(t.id, tuple(float(v) for v in t.quad.bbox), t.text) for t in el.texts if not t.hidden],
                 "par": [(par.id, tuple(float(v) for v in par.quad.bbox), " ".join(texts.get(lid, "") for lid in par.line_ids)) for par in (lay.paragraphs if lay else [])]}
        fn_new = _to_source_fn(_geom(spec), store)
        for kind in ("t", "par"):
            ks = [(eid, q) for eid, q in items if ("par" if q.get("field") == "role" else "t") == kind]
            pool = pools[kind]
            if not ks or not pool:
                continue
            src_pool = None
            anc_src, anc_frac = [], []
            for eid, q in ks:
                an = q.get("anchor") or {}
                box = an.get("box") or q.get("focus") or q.get("box")
                if not box:
                    continue
                text = an.get("text", q.get("system_value") if kind == "t" else "")
                text = (text, *vals.get((page, eid), [])) if kind == "t" else text
                if an.get("geom"):
                    anc_src.append((eid, _src_boxes(_to_source_fn(an["geom"], store), [tuple(box)])[0], text))
                else:
                    anc_frac.append((eid, _frac_box(box, aspect), text))
            if anc_src:
                src_pool = _src_boxes(fn_new, [x[1] for x in pool])
                for eid, new in _match(anc_src, [(x[0], b, x[2]) for x, b in zip(pool, src_pool)], p).items():
                    out[(page, eid)] = new
            if anc_frac:
                taken = set(out.values())
                rest = [x for x in pool if x[0] not in taken]
                for eid, new in _match(anc_frac, [(x[0], _frac_box(x[1], aspect), x[2]) for x in rest], p).items():
                    out[(page, eid)] = new
    with _REMAP_LOCK:
        _REMAP[ckey] = out
        while len(_REMAP) > 16:
            _REMAP.pop(next(iter(_REMAP)))
    return out


@dataclass
class _Ctx:
    """判斷回答狀態用的資料：工作的使用者修正單（鍵）、現在產物裡有的元素、②重跑後對回來的元素。"""

    applied: set
    present: Optional[set] = None  # （頁、編號）；None：產物還沒好（或正在處理中），當作都在
    moved: Optional[dict] = None  # （頁、舊編號）→ 新編號

    def has(self, page: Any, eid: Any) -> bool:
        return self.present is None or (int(page or 0), eid) in self.present

    def target(self, page: Any, eid: Any) -> Optional[str]:
        """現在要套用到哪個元素：還在就是原本的編號；②重跑後換了編號就是對回來的新編號；都找不到是 None。"""
        if self.has(page, eid):
            return eid
        return (self.moved or {}).get((int(page or 0), eid))


def _context(pipe, job_id: str, labels: dict[str, Any]) -> _Ctx:
    applied = _applied_keys(pipe)
    try:
        if _jobs().status(job_id)["status"] in ("queued", "running"):
            return _Ctx(applied)  # 處理中：產物可能新舊混在一起，先不判斷對不對得到
        a = _arts(pipe)
    except (HTTPException, KeyError):
        return _Ctx(applied)
    present = _present(a)
    return _Ctx(applied, present, _remap(pipe, a, labels.get("answers", []), present))


def _view(labels: dict[str, Any], ctx: _Ctx) -> dict[str, Any]:
    """出題用的回答清單：②重跑後對到新元素的回答，也算新元素那一題已經回答過（不重問）。"""
    if not ctx.moved:
        return labels
    extra = []
    for a in labels.get("answers", []):
        q = a.get("question") or {}
        page, eid = q.get("page_index"), q.get("element_id")
        new = ctx.moved.get((int(page or 0), eid)) if eid else None
        if not new:
            continue
        group = "role" if q.get("field") == "role" else "text"
        extra.append({**a, "question_id": question_id(group, int(page or 0), new, q.get("field")), "remapped_from": a.get("question_id")})
    return {**labels, "answers": list(labels.get("answers", [])) + extra}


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
    # 每一層目前分層抽到、已經回答的題數（各層盡量一樣多）；②重跑後對到新元素的同一筆回答只算一次
    have: dict[str, int] = {}
    for a in answered.values():
        s = ((a.get("question") or {}).get("sampling") or {})
        if a.get("answer") in ("right", "wrong") and s.get("method") == "stratified" and not a.get("remapped_from"):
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
            # inclusion_probability：抽到這一題時這一層已經抽走的比例（不是抽中機率，見開頭「怎麼挑題」；權重用 feedback.label_design_weights）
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
    a = _arts(pipe)
    with _lock(pipe):
        labels = _read(pipe)
        view = _view(labels, _context(pipe, job_id, labels))
        picks = select(cands, view, n, p)
        answered = _answered(view)
        open_ = sorted((c for c in cands if c.id not in answered), key=lambda c: (c.confidence, c.u))
        low_rank = {c.id: i + 1 for i, c in enumerate(open_)}
        w = min(int(width or p["crop_width_default"]), int(p["crop_width_max"]))
        qs = [_question_json(job_id, c, s, low_rank, len(open_), w) for c, s in picks]
        now = time.time()
        by_id = {c.id: c for c, _ in picks}
        for q in qs:  # 記下出過的題目（回答時用這份快照：使用者判斷的就是這個值）；錨點只留在伺服器
            c = by_id[q["id"]]
            spec = a.specs[c.page_index]
            anchor = {"kind": "par" if c.field == "role" else "t", "box": [round(v, 6) for v in (c.bbox or c.box)], "text": c.anchor_text, "geom": _geom(spec)}
            labels["served"][q["id"]] = {**{k: v for k, v in q.items() if k != "image"}, "anchor": anchor, "served_at": now}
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
    （訓練用的行影像由 eval/ocr_dataset.py 另外從工作影像裁）。同一塊、同一寬度、同一個 focus 有 ETag（工作重跑、影像改變時跟著變）。
    數字要有限、絕對值不超過 crop_box_limit（頁面座標的合理範圍），否則回 422。"""
    pipe = _pipe(job_id)
    p = _params()
    lim = float(p["crop_box_limit"])

    def four(text: str, name: str) -> list[float]:
        try:
            out = [float(v) for v in text.split(",")]
        except ValueError:
            raise HTTPException(422, f"{name} 要是四個數字：x0,y0,x1,y1。")
        if len(out) != 4 or not all(math.isfinite(v) and abs(v) <= lim for v in out):
            raise HTTPException(422, f"{name} 要是四個數字：x0,y0,x1,y1（頁面上的位置，頁寬為 1）。")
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

    return {label_correction_key(c.page_index, c.element_id, c.field, c.new_value) for c in pipe.corrections if _is_user(c)}


def _fix_value(a: dict[str, Any]) -> Optional[str]:
    """「錯」而且給了和系統不一樣的答案：那個答案；否則 None。"""
    q = a.get("question") or {}
    v = a.get("value")
    if a.get("answer") != "wrong" or v is None or not str(v).strip() or v == q.get("system_value"):
        return None
    return v


def _is_applied(a: dict[str, Any], ctx: Any) -> bool:
    """這一筆回答的修正已經套用、而且現在還有效（工作的修正單裡有、指的元素還在或已經對回來）。ctx 可以是 _Ctx 或修正單鍵的集合（舊用法）。"""
    from ..eval.feedback import label_correction_key

    if not isinstance(ctx, _Ctx):
        ctx = _Ctx(set(ctx))
    q = a.get("question") or {}
    v = a.get("value")
    if a.get("answer") != "wrong" or v is None or not str(v).strip():
        return False
    page, eid, fld = q.get("page_index"), q.get("element_id"), q.get("field")
    if label_correction_key(page, eid, fld, v) in ctx.applied and ctx.has(page, eid):
        return True
    new = (ctx.moved or {}).get((int(page or 0), eid)) if not ctx.has(page, eid) else None
    return bool(new) and label_correction_key(page, new, fld, v) in ctx.applied


def pending_corrections(labels: dict[str, Any], ctx: Any) -> list[dict[str, Any]]:
    """還沒套用的修正，CorrectionIn 格式（POST /api/jobs/{id}/corrections 可以直接送）。同一題只留最後一次的答案。
    ②重跑後換了編號的元素，用對回來的新編號；找不到的（orphaned）不列。"""
    if not isinstance(ctx, _Ctx):
        ctx = _Ctx(set(ctx))
    out = []
    for a in _answered(labels).values():
        q = a.get("question") or {}
        v = _fix_value(a)
        if v is None or _is_applied(a, ctx):
            continue
        target = ctx.target(q.get("page_index"), q.get("element_id"))
        if target is None:
            continue
        out.append({"field": q.get("field"), "value": v, "element_id": target, "page": int(q.get("page_index") or 0) + 1})
    return out


def orphaned_corrections(labels: dict[str, Any], ctx: _Ctx) -> list[dict[str, Any]]:
    """改好的字（或選的角色）對不到現在的元素：②重跑後那一塊找不到了。不套用、不鎖定（可以復原、重答）；網頁請使用者在結果畫面直接改。"""
    out = []
    for a in _answered(labels).values():
        q = a.get("question") or {}
        v = _fix_value(a)
        if v is None or _is_applied(a, ctx) or ctx.target(q.get("page_index"), q.get("element_id")) is not None:
            continue
        out.append({"answer_id": a.get("answer_id"), "question_id": a.get("question_id"), "field": q.get("field"), "value": v,
                    "system_value": q.get("system_value"), "page": int(q.get("page_index") or 0) + 1})
    return out


_CAL_FILES: dict[str, tuple] = {}  # 檔案路徑 → （修改時間、大小、內容）
_CAL_LOCK = threading.Lock()


def _cached_json(path: Path) -> Any:
    try:
        stt = path.stat()
    except OSError:
        return None
    sig = (stt.st_mtime_ns, stt.st_size)
    k = str(path)
    with _CAL_LOCK:
        hit = _CAL_FILES.get(k)
    if hit is not None and hit[0] == sig:
        return hit[1]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = None
    with _CAL_LOCK:
        _CAL_FILES[k] = (sig, data)
        if len(_CAL_FILES) > 4096:
            _CAL_FILES.clear()
    return data


def _label_rows(data: Any, sample: str) -> list[dict[str, Any]]:
    rows = []
    if not isinstance(data, dict):
        return rows
    for a in _answered(data).values():
        q = a.get("question") or {}
        if a.get("answer") in ("right", "wrong") and q.get("field") == "text" and q.get("confidence") is not None:
            rows.append({"sample": sample, "stage": 3, "field": "text", "system_confidence": q.get("confidence"),
                         "corrected": a.get("answer") == "wrong", "sampling": q.get("sampling")})
    return rows


def _server_calibration(job_id: str, consented: bool) -> dict[str, Any]:
    """「再累積 N 筆就可以校正信心值」：只算會進到校準的答案——這台伺服器上「勾了同意」的工作的快速檢查（文字題）。
    calibrate 讀的是回饋庫（只收同意的工作），沒同意的工作的答案只留在工作裡，算進來會讓人以為夠了（審查 2026-12-06）。
    夠不夠看的是真的建一次校準表（feedback.calibration_from_labels，全部的答案依設計權重加權）：
    至少 calib_min_total 筆、對與錯各至少 calib_min_each 筆、至少兩個信心區間各有 calib_min_per_bin 筆。
    另外回傳這份工作自己的筆數（this_job）與是否算進去（counted）。讀檔依修改時間快取（工作多時不必每次全部重讀）。"""
    from ..eval.feedback import _p as feedback_params
    from ..eval.feedback import calibration_from_labels, labeling_summary

    p = _params()
    rows: list[dict[str, Any]] = []
    root = Path(_jobs().root)
    this_job = 0
    for f in root.glob("*/labels/labels.json"):
        jdir = f.parent.parent
        state = _cached_json(jdir / "job.json")
        if not isinstance(state, dict):
            continue  # 已經刪除的工作（只剩下 labels/）不算
        mine = jdir.name == job_id
        r = _label_rows(_cached_json(f), jdir.name)
        if mine:
            this_job = len(r)
        if state.get("allow_training"):
            rows += r
    s = labeling_summary(rows, 3, "text")
    tab = calibration_from_labels(rows, 3, "text")
    need = max(s["more_total"], s["more_right"], s["more_wrong"])
    if not tab.sufficient and need == 0:  # 筆數夠了，但信心值太集中（有效的信心區間不到兩個）：再答一些
        need = int(feedback_params(None)["calib_min_per_bin"])
    return {"field": "text", **s, "ready": bool(tab.sufficient), "ece": tab.ece, "more_answers": 0 if tab.sufficient else need,
            "scope": "consented", "this_job": this_job, "counted": bool(consented),
            "noisy": bool(tab.sufficient) and s["rows"] < int(p["calib_noisy_below"])}


def _summary(pipe, labels: dict[str, Any], ctx: _Ctx, job_id: str, calibration: bool = False) -> dict[str, Any]:
    last = _answered(labels)
    vals = list(last.values())
    pend = pending_corrections(labels, ctx)
    orphans = orphaned_corrections(labels, ctx)
    undoable = next((a.get("answer_id") for a in reversed(labels.get("answers", [])) if not _is_applied(a, ctx)), None)
    consented = bool(pipe.state.get("allow_training", False))
    return {
        "answered": sum(1 for a in vals if a.get("answer") in ("right", "wrong")),
        "right": sum(1 for a in vals if a.get("answer") == "right"),
        "wrong": sum(1 for a in vals if a.get("answer") == "wrong"),
        "fixed": sum(1 for a in vals if _fix_value(a) is not None),
        "skipped": sum(1 for a in vals if a.get("answer") == "skip"),
        "pending": pend,
        "applied": sum(1 for a in vals if _is_applied(a, ctx)),
        "orphaned": orphans,
        "undoable": undoable,
        "consented": consented,
        "calibration": _server_calibration(job_id, consented) if calibration else None,
    }


def _sync_dataset(job_id: str, pipe, labels: dict[str, Any]) -> None:
    """同意用於改善辨識的工作：把快速檢查的確認、標錯、還沒套用的改字同步進回饋資料庫（快速檢查來的項目整批換新；
    還沒套用的改字以 lbl- 開頭的修正單（附系統當時的值）放進去，套用後換成工作的修正單 u-…，文字辨識訓練資料也拿得到那些字）。
    讀改寫走 JobManager.update_dataset（每份工作一把鎖，和一般的修正、評分不會互相蓋掉）。沒同意就什麼都不做。"""
    from ..eval.feedback import is_label_item, labels_feedback_items

    jobs = _jobs()
    if not pipe.state.get("allow_training") or getattr(jobs, "feedback_root", None) is None:
        return
    ctx = _context(pipe, job_id, labels)
    items = labels_feedback_items(labels, pipe.corrections)
    cors = []
    for c in items["corrections"]:
        if _is_applied({"answer": "wrong", "value": c.new_value, "question": {"page_index": c.page_index, "element_id": c.element_id, "field": c.field}}, ctx):
            continue  # 已經套用（例如②重跑後對到新編號再套用的）：工作的修正單 u-… 已經在回饋庫
        target = ctx.target(c.page_index, c.element_id) or c.element_id
        d = c.model_copy(update={"element_id": target}).model_dump(mode="json")
        d.update(items["snapshots"].get(c.id, {}))
        cors.append(d)

    def update(data: dict[str, Any]) -> dict[str, Any]:
        for key in ("confirmations", "issues"):
            data[key] = [x for x in data.get(key, []) if not is_label_item(x)] + items[key]
        data["corrections"] = [x for x in data.get("corrections", []) if not str((x or {}).get("id", "")).startswith("lbl-")] + cors
        if not data["issues"]:
            data.pop("issues")
        return data

    update_dataset = getattr(jobs, "update_dataset", None)
    if update_dataset is not None:
        update_dataset(job_id, update)


def _check_job(pipe) -> None:
    if not (Path(pipe.dir) / "job.json").exists():
        raise HTTPException(404, "找不到這份工作（可能已過保留期限而刪除）。")


@router.get("/api/jobs/{job_id}/labels")
def labels_summary(job_id: str, calibration: bool = Query(True, description="false：不算 calibration（結果卡片的入口只要知道有沒有還沒套用的修正）")) -> dict[str, Any]:
    """回答的統計：answered（對＋錯）、right、wrong、fixed（錯而且給了答案）、skipped、pending（還沒套用的修正，CorrectionIn 格式）、
    applied（已套用、鎖定、而且現在還有效的）、orphaned（改好的字對不到現在的元素：②重跑後那一塊找不到了，見「重新對位」）、
    undoable（可以復原的最後一題的 answer_id）、consented、
    calibration（會進到校準的答案——這台伺服器上勾了同意的工作的快速檢查文字題：rows、right、wrong、by_method、more_total 還差幾筆、
    more_right、more_wrong；ready 現在夠不夠建校準表、ece 加權後的校準誤差（不夠時是 null）、more_answers 大約還要答幾題（網頁的
    「再累積 N 筆」）、noisy 建得出表但筆數少（雜訊大）、this_job 這份工作自己的筆數、counted 這份工作算不算進去（有沒有勾同意））。
    只讀，不寫任何檔案。calibration=false 時 calibration 為 null（省掉讀其他工作的答案）。"""
    pipe = _pipe(job_id)
    labels = _read(pipe)
    return _summary(pipe, labels, _context(pipe, job_id, labels), job_id, calibration=calibration)


@router.post("/api/jobs/{job_id}/labels")
def post_labels(job_id: str, body: LabelsIn) -> dict[str, Any]:
    """回答（可以一次送好幾筆）。每筆的結果：saved、duplicate（同一個 answer_id 已經收過）、replaced（同一題改答案）、
    locked（這一題的修正已經套用，不能改）、unknown_question（沒出過這題）、invalid（角色題的答案不是認得的角色）。
    回傳的 summary 不含 calibration（每答一題都算一次全伺服器的統計太浪費；結束畫面用 GET /labels）。"""
    pipe = _pipe(job_id)
    results = []
    with _lock(pipe):
        _check_job(pipe)
        labels = _read(pipe)
        ctx = _context(pipe, job_id, labels)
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
            if any(_is_applied(a, ctx) for a in prev):
                results.append({"answer_id": it.answer_id, "status": "locked"})
                continue
            labels["answers"] = [a for a in labels["answers"] if a.get("question_id") != it.question_id]
            labels["answers"].append({"answer_id": it.answer_id, "question_id": it.question_id, "answer": it.answer, "value": value,
                                      "at": time.time(), "question": q})
            ids.add(it.answer_id)
            results.append({"answer_id": it.answer_id, "status": "replaced" if prev else "saved"})
        _write(pipe, labels)
    _sync_dataset(job_id, pipe, labels)
    _jobs().emit("labels", job=job_id)  # 學習系統的事件（只帶工作編號；觀察員自己讀 labels.json）
    return {"results": results, "summary": _summary(pipe, labels, ctx, job_id)}


@router.post("/api/jobs/{job_id}/labels/undo")
def undo_label(job_id: str, body: Optional[UndoIn] = None) -> dict[str, Any]:
    """復原一題：拿掉那一筆回答，回傳它與那一題（含裁切圖網址，前端可以直接再問一次）。
    已經套用的修正（在工作的修正單裡、而且還有效）不能復原：回 409。沒有可以復原的回答時 undone 為 null
    （指定的 answer_id 不在：可能從沒送到，或同一題已經在別的視窗重新回答過——網頁會說明）。同一個 answer_id 重複呼叫沒有關係。"""
    pipe = _pipe(job_id)
    with _lock(pipe):
        _check_job(pipe)
        labels = _read(pipe)
        ctx = _context(pipe, job_id, labels)
        answers = labels["answers"]
        target = None
        if body is not None and body.answer_id:
            target = next((a for a in answers if a.get("answer_id") == body.answer_id), None)
        elif answers:
            target = answers[-1]
        if target is None:
            return {"undone": None, "question": None, "summary": _summary(pipe, labels, ctx, job_id)}
        if _is_applied(target, ctx):
            raise HTTPException(409, "這一題的修正已經套用（鎖定），不能復原。")
        labels["answers"] = [a for a in answers if a is not target]
        _write(pipe, labels)
    _sync_dataset(job_id, pipe, labels)
    _jobs().emit("labels", job=job_id)  # 學習系統的事件（只帶工作編號；觀察員自己讀 labels.json）
    q = {k: v for k, v in (target.get("question") or {}).items() if k not in ("served_at", "anchor")}
    if q.get("box"):
        q["image"] = crop_url(job_id, int(q.get("page") or 1), q["box"], int(_params()["crop_width_default"]), q.get("focus"))
    return {"undone": {k: v for k, v in target.items() if k != "question"}, "question": q or None, "summary": _summary(pipe, labels, ctx, job_id)}


@router.post("/api/jobs/{job_id}/labels/apply", status_code=202)
def apply_labels(job_id: str) -> dict[str, Any]:
    """一次套用所有還沒套用的修正（信心值 1.0、從受影響的階段重跑、之後重跑不覆蓋）。在這份工作的鎖裡算「還沒套用的」再加修正單，
    所以兩個視窗都按「套用」也只會套用一次（第二個回 applied 0）。②重跑後換了編號的元素用對回來的新編號。
    沒有要套用的就不重跑。回傳 {"applied": 筆數, "orphaned": 對不到的筆數, "status": 工作狀態}。"""
    from ..pipeline.runner import user_correction
    from . import app as appmod

    first = _pipe(job_id)
    with _lock(first):
        pipe = _pipe(job_id)  # 在鎖裡重新讀工作狀態：另一個視窗剛加的修正單也看得到
        labels = _read(pipe)
        ctx = _context(pipe, job_id, labels)
        pend = pending_corrections(labels, ctx)
        orphans = len(orphaned_corrections(labels, ctx))
        if not pend:
            return {"applied": 0, "orphaned": orphans, "status": _jobs().status(job_id)}
        existing = len(pipe.corrections)
        cors = []
        for i, it in enumerate(pend):
            stage = appmod.FIELD_STAGE[it["field"]]
            if it["field"] == "text" and it["element_id"] and "-t-" in it["element_id"]:
                stage = 3
            cors.append(user_correction(stage, it["field"], it["value"], it["element_id"], it["page"] - 1, n=existing + i))
        _jobs().add_corrections(job_id, cors)
    _sync_dataset(job_id, _pipe(job_id), labels)
    return {"applied": len(cors), "orphaned": orphans, "status": _jobs().status(job_id)}
