"""回饋資料：把使用者（產品創辦人）的修正與評價存成可用的資料。

一、.feedback.json 的格式（放在樣本旁邊，與樣本同名；也可以用 FeedbackStore.add 存進回饋庫）：

    {
      "schema": "mortise.feedback/1",
      "sample": "slides/季報.pdf",          ← 樣本路徑（相對於樣本目錄）；放在樣本旁邊時可省略
      "author": "founder",                   ← （可選）
      "created": "2026-11-21T10:00:00",      ← （可選）
      "comments": ["標題字型不對", "..."],   ← 自由文字意見（也接受單一字串 "comment"）
      "page_ratings": [                      ← 「這一頁整體評分」（正向或負向都可以）
        {"page_index": 0, "score": 4, "max_score": 5, "comment": "排版很接近"}],
      "corrections": [                       ← 修正：沿用 mortise.artifacts.Correction 的欄位
        {"target_stage": 5, "page_index": 0, "element_id": "p001-…", "field": "font_family",
         "new_value": "Noto Sans TC", "instruction": "",
         "system_value": "Arial", "system_confidence": 0.62}],   ← （可選）系統當時的值與信心值快照
      "confirmations": [                     ← 「這個元素是對的」（正向回饋）
        {"target_stage": 3, "page_index": 0, "element_id": "p001-…", "field": "text",
         "system_value": "…", "system_confidence": 0.9}],
      "issues": [                            ← （可選，2026-11 追加）使用者標的問題（網頁的「回報錯誤」與標籤）
        {"page_index": 0, "element_id": "p001-…", "tags": ["font_wrong"], "comment": "…", "correct": false,
         "system_value": "…", "system_confidence": 0.8}],   ← （可選）被標錯的元素當時的值與信心值（⑦報告的元素信心值）
      "snapshot_missing": ["u-…"],           ← （可選，2026-11 追加）當時沒有記下系統值的修正單 id（這幾筆不能拿來校準信心值）
      "job": {"job_id": "…", "filename": "季報.pdf", "consented": false},   ← （可選）來自哪一份工作
      "exported_with": {"version": "mortise-0.1.0+…", "name": "樟雀-07"}   ← （可選）匯出時的引擎版本
    }
  修正單的 id 可省略（依內容自動產生，重複匯入不會重複）；source 一律是 user。
  追加的欄位都是頂層的選填欄位（issues、snapshot_missing、job、exported_with）：舊檔案照常讀；舊版程式讀新檔案時會略過
  這幾個頂層欄位（所以修正單裡不放新的鍵：修正單是 Correction 格式，多一個鍵舊版程式就讀不了）。
  2026-11-23 以前匯出的回饋包，修正單裡可能有 "system_value_missing": true（同 snapshot_missing），照樣讀得懂。
  不受信任的檔案（例如別人交來的回饋包）：job_id、修正單 id、feedback_id 只接受英數、減號與底線（job_id 只接受英數與減號，
  與工作編號相同），不合格的 job_id 丟掉、id 換成內容雜湊；樣本名只取檔名。寫檔前一律確認路徑還在目標目錄底下。
  field 用該階段產物中的欄位名稱，例如 ③ 的 text、font_size、bold、color；④ 的 role、alignment；
  ⑤ 的 font_family、size_pt；② 的 size（頁面實際尺寸）；"element" 表示整個元素（網頁的「這個元素對／錯」）。

二、FeedbackStore：存、依樣本讀、轉成標註資料（JSONL）、統計每個欄位被修正的比例。
  標註資料每一列：sample、page_index、stage、element_id、field、system_value、system_confidence、
  correct_value、corrected（是否被修正）、kind（correction／confirmation）、feedback_id、instruction。
  系統當時的值：優先用回饋裡的快照；沒有快照時，到該樣本的流水線工作目錄裡找
  （resolve_value：在該階段的產物中找 id 相符的元素，再找欄位；找不到就留空並標 resolved=false）。
  文字（field = text）取整行或整段的字（不是第一個樣式段），信心值用③的文字信心值（擷取產線是精確的，記 1.0；
  段落取各行最低的）；整個元素（field = element）取⑦報告的元素信心值（網頁上顯示的那個）。
  網頁的「這個元素是錯的」（issues 裡 correct = false 而且有 element_id），以及對某個元素「回報錯誤」（有 element_id 與標籤、
  沒填 correct：網頁的回報表單就是這樣送的）也變成標註資料（kind = flag、corrected = true），
  和「這個元素是對的」（confirmation）一起，就是元素層級的校準資料（calibrate --field element）。
  同一份工作從兩個來源進來（自動收的回饋庫、使用者匯出的回饋包）時：修正依修正單 id、確認與標錯依內容只算一次；
  評分、標記、意見要合在一起看時用 merge_feedback（依內容去重）。

三、apply_feedback：把回饋的修正單送進 Pipeline 重跑（使用者修正鎖定，之後重跑不會被覆蓋）。

三之一、回饋包（網頁「匯出回饋」下載的 <原檔名>.mortise-feedback.zip，見 write_bundle）：
    README.txt                   白話說明
    report.json                  還原度報告（工作還沒處理完或失敗時沒有這個檔）
    sample/<原檔>                使用者上傳的原始檔
    sample/<原檔主檔名>.feedback.json   回饋（本格式）；和原檔放在同一個目錄，所以 sample/ 本身就是一個樣本目錄
  讀回：FeedbackStore.import_bundle(zip)，或 python -m mortise.eval feedback-import 回饋包.zip --store 回饋庫目錄。

四、信心值校準：由（系統當時的信心值、是否被修正）做分箱可靠度表（等寬分箱），
  可靠度 = 該箱中「沒有被修正」的比例；用加權的相鄰違反合併法（PAV）把各箱可靠度修成單調不減，
  再於各箱平均信心值之間線性內插，得到「原始信心值 → 校準後信心值」的對應。
  樣本總數或有效箱數不足時回報 sufficient=false 與原因，calibrate() 原樣交回原始信心值，不硬算。
  另外「被修正的」與「沒被修正的」（看過、確認是對的）各至少 calib_min_each 筆才建表：只有修正、沒有確認的資料
  有選擇偏差（只看到錯的，會把任何信心值都校準成 0），反過來也一樣。

五、快速檢查（2026-12 追加；網頁的「快速檢查」，api/labeling.py）：系統挑題、使用者判斷對錯。
  回答存在工作目錄 labels/labels.json（隨工作刪除），轉成回饋時沿用上面的格式（labels_feedback_items）：
    「對」→ confirmations（③文字行：target_stage 3、field text；④段落角色：4、role），附系統值與信心值快照；
    「錯」→ issues（correct = false，另有選填的 target_stage、field：標註資料用這個階段與欄位，不是整個元素）；
    「錯」而且打了正確的字（或選了正確的角色）→ 另一張使用者修正單（信心值 1.0）。同一個目標的「錯」與修正，
      標註資料只算一筆修正（_merge_targeted_flags），不會在校準時被算成兩次錯。
  每筆確認與標錯都帶 sampling（選填）：
    {"source": "quick_label", "question_id", "answer_id", "kind"（text_line／table_cell／role），
     "method": "uncertain"（挑最沒把握的）或 "stratified"（依信心區間分層隨機抽的），
     "stratum"（例如 "text:0.70-0.85"）, "stratum_size"（那一層當時可以出的題數）, "stratum_rank"（在那一層隨機順序裡的位置）,
     "inclusion_probability"（名稱沿用舊格式；記的是「抽到這一題時，這一層已經抽走的比例」＝(位置 + 1) ÷ 層的大小，挑最沒把握的記 1。
       它不是這一題的抽中機率，不要直接拿 1 ÷ inclusion_probability 當權重：同一層先抽到的記得比較小，k 題的權重加起來會變成
       層的大小 × (1 + 1/2 + … + 1/k)。權重一律用 label_design_weights（審查 2026-12-06）), "u"（隨機數）}
  為什麼要混入分層隨機抽的題目：只挑最沒把握的題目，高信心的區間完全沒有樣本，校準表在那一段只能照最後一個有資料的箱子畫平，
  高信心的值全部被壓低。合成母體的模擬（20 份工作、每份 120 行、每份答 20 題、重複 200 次；真正的可靠度是信心值的三次方；
  2026-12-06）：校準後所有行的平均誤差——不校準 0.19、只挑最沒把握的 0.31（比不校準還差）、混入 30% 分層隨機 0.06 到 0.07。
  權重（label_design_weights，事後依實際答了幾題算；出題當下記的 inclusion_probability 只在缺資料時備用，見上）：
    挑題只看信心值（加上固定的隨機數），所以「同一個信心值」底下被問到的和沒被問到的一樣容易錯；但校準表是「一箱一個比例」，
    一個箱裡低信心的題目被問得多、高信心的被問得少，不加權時箱內的錯誤比例會偏向低信心那一端——偏差來自分箱，加權才修正
    （審查 2026-12-06 更正「不加權本來就不偏」的說法）。信心值分散時影響小（上面的模擬：不加權 0.058、加權 0.065、只用分層題目 0.068；
    每份答 60 題時 0.030、0.036、0.046），信心值擠在一起時影響大（審查的合成模擬，九成的行信心值在 0.95 以上：不校準 0.054、
    只挑最沒把握的 0.080、混合不加權 0.064（比不校準還差）、混合加權 0.023、純隨機 0.024）。
    加權也修正 ECE：不加權的 ECE 只是「問過的題目」的（低信心的題目佔太多：模擬裡報 0.31，真正的是 0.19），加權後才是「所有元素」的（報 0.19）。
    資料少時加權反而比較雜（同一個審查模擬，只有 5 份工作、約 100 筆：加權 0.108、不加權 0.075；只用分層題目 30 次全部建不出表）：
    約 200 筆以上（約 10 份文件）再相信校準表；網頁的提示在筆數少於 labeling 的 calib_noisy_below（初始值 200）時說「結果會比較粗略」。
    calibration_from_annotations（python -m mortise.eval calibrate）在資料帶有抽題資訊時自動加權（scope 後面有 :weighted）；
    calibration_from_labels 可以指定 combined（預設）、stratified（只用分層題目）、all（不加權），輸出格式都相同。
  已知限制：「跳過」與使用者先在別處改過的元素不再出題（視為與對錯無關的缺漏）；模擬的母體是合成的，真實文件還沒驗證；
  如果以後挑題用了信心值以外的線索（例如字的長度、版面位置），不加權的校準表就會偏，那時要用 stratified 或 combined。

已知限制：
- 只有「明確」的修正與確認才算數；使用者看過但沒動的欄位不會自動當成正確（那會讓可靠度偏高）。
- resolve_value 是通用的產物搜尋：同一元素下有多個同名欄位（例如一行有多個樣式段的字型）時取第一個（文字除外，見上）。
- 校準表是全域或依欄位分開建；尚未依輸入類型（截圖／照片）分層。

可單獨升級的點：分層校準（依階段×欄位×輸入類型）；改用 isotonic regression 或 Platt scaling；
回饋介面直接寫入系統值快照（就不必回頭查工作目錄）。
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

import numpy as np
from pydantic import BaseModel

from ..artifacts import Correction, CorrectionSource, FidelityReport, Measured

SCHEMA = "mortise.feedback/1"

DEFAULT_PARAMS: dict[str, Any] = {
    "calib_bins": 10,  # 校準分箱數（等寬，信心值 0 到 1）
    "calib_min_total": 50,  # 至少要有幾筆（信心值、是否修正）才建校準表（筆）
    "calib_min_per_bin": 5,  # 一箱至少幾筆才算有效箱（筆）
    "calib_min_bins": 2,  # 至少要有幾個有效箱才能內插（箱）
    "calib_min_each": 5,  # 「被修正的」與「沒被修正的」各至少幾筆（筆）：只有一種時有選擇偏差，不建表
    "calib_max_bin_share": 0.5,  # （初始值）加權校準（快速檢查的資料）：等寬分箱裡有一箱超過這個比例的資料，就改用等量分箱（0 到 1）。依據：合成掃描 68 筆標註有 65 筆（96%）擠在 0.9 到 1.0 那一箱；信心值分散的合成母體（模擬 20 份工作）最大的一箱佔 19% 到 32%，不會觸發
}


def _p(params: dict | None) -> dict[str, Any]:
    p = dict(DEFAULT_PARAMS)
    if params:
        p.update(params)
    return p


def _digest(*parts: Any) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")).hexdigest()[:12]


_SAFE_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
_SAFE_JOB_ID = re.compile(r"[A-Za-z0-9-]{1,64}")


def safe_id(value: Any) -> bool:
    """修正單 id、feedback_id：只接受英數、減號與底線（最多 64 字），可以直接當檔名的一部分。"""
    return isinstance(value, str) and _SAFE_ID.fullmatch(value) is not None


def safe_job_id(value: Any) -> bool:
    """工作編號：只接受英數與減號（與 api/jobs.py 的 _safe_id 相同）。"""
    return isinstance(value, str) and _SAFE_JOB_ID.fullmatch(value) is not None


def safe_filename(name: Any, default: str = "upload") -> str:
    """不受信任的檔名：只取最後一段（去掉目錄與 ..），去掉控制字元；剩下空的或是 . 與 .. 時用 default。"""
    base = str(name or "").replace("\\", "/").split("/")[-1]
    base = "".join(ch for ch in base if ch >= " " and ch != "\x7f").strip()
    return default if base in ("", ".", "..") else base


def inside(root: Path, path: Path) -> Path:
    """確認 path 在 root 底下（解析符號連結與 .. 之後）；不在就丟 ValueError。回傳 path。"""
    r, q = Path(root).resolve(), Path(path).resolve()
    if q != r and r not in q.parents:
        raise ValueError(f"路徑跑到目標目錄外面了：{path}")
    return Path(path)


def _jsonable(v: Any) -> Any:
    if isinstance(v, BaseModel):
        return v.model_dump(mode="json")
    if isinstance(v, Enum):
        return v.value
    if isinstance(v, (list, tuple)):
        return [_jsonable(x) for x in v]
    return v


# ====================================================================== 格式


@dataclass
class PageRating:
    page_index: Optional[int]  # None 表示整份文件
    score: float
    max_score: float = 5.0
    comment: str = ""


@dataclass
class Confirmation:
    target_stage: int
    field: str
    element_id: Optional[str] = None
    page_index: Optional[int] = None
    comment: str = ""
    system_value: Any = None
    system_confidence: Optional[float] = None
    sampling: Optional[dict] = None  # （選填，2026-12 追加）快速檢查的抽題方式與機率（見開頭「五」）；沒有就不寫


@dataclass
class FlaggedIssue:
    """使用者標的問題（「這裡有錯」與標籤）。tags 的建議值見 TAGS。"""

    page_index: Optional[int] = None
    element_id: Optional[str] = None
    tags: list[str] = field(default_factory=list)
    comment: str = ""
    correct: Optional[bool] = None  # False：使用者說這個元素是錯的；None：只是整頁的標籤或意見
    system_value: Any = None  # （選填）被標錯的元素當時的值（文字框是它的字）
    system_confidence: Optional[float] = None  # （選填）被標錯的元素當時的信心值（⑦報告的元素信心值）
    # （選填，2026-12 追加，快速檢查用）錯的是哪個階段的哪個欄位（例如③的 text、④的 role）與抽題方式。
    # 有 target_stage 與 field 時，標註資料用這個階段與欄位（不是整個元素）；沒有就照舊（④的 element）。見開頭「五」
    target_stage: Optional[int] = None
    field: Optional[str] = None
    sampling: Optional[dict] = None


def is_element_flag(i: "FlaggedIssue") -> bool:
    """使用者說「這個元素有錯」：明確標了 correct = false，或對某個元素回報了錯誤（有元素編號與標籤、沒填 correct）。"""
    return bool(i.element_id) and (i.correct is False or (i.correct is None and bool(i.tags)))


# 網頁「回報錯誤」的標籤建議值（與回饋 API 契約一致）→ 白話說明
TAGS = {
    "text_wrong": "字認錯了", "font_wrong": "字型不對", "size_wrong": "字的大小不對", "color_wrong": "顏色不對",
    "position_wrong": "位置不對", "missing": "少了東西", "extra": "多了東西", "table_wrong": "表格不對",
    "layout_broken": "版面亂掉", "corners_wrong": "紙張四角找錯", "other": "其他",
    "role_wrong": "段落的角色不對（例如標題被當成內文）",  # 2026-12 追加：快速檢查的④角色題
}


@dataclass
class Feedback:
    sample: str
    corrections: list[Correction] = field(default_factory=list)
    snapshots: dict[str, dict[str, Any]] = field(default_factory=dict)  # 修正單 id → {"system_value", "system_confidence"}（或 {"system_value_missing": True}）
    confirmations: list[Confirmation] = field(default_factory=list)
    page_ratings: list[PageRating] = field(default_factory=list)
    comments: list[str] = field(default_factory=list)
    author: str = ""
    created: str = ""
    feedback_id: str = ""
    issues: list[FlaggedIssue] = field(default_factory=list)
    job: dict[str, Any] = field(default_factory=dict)
    exported_with: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        cors, missing = [], []
        for c in self.corrections:
            d = c.model_dump(mode="json")
            snap = self.snapshots.get(c.id, {})
            if snap.get("system_value_missing"):
                missing.append(c.id)  # 放頂層（舊版程式讀修正單時不接受多的鍵）
            else:
                d.update({k: v for k, v in snap.items() if k in ("system_value", "system_confidence")})
            cors.append(d)
        out = {"schema": SCHEMA, "sample": self.sample, "feedback_id": self.feedback_id, "author": self.author, "created": self.created,
               "comments": self.comments, "page_ratings": [asdict(r) for r in self.page_ratings], "corrections": cors,
               "confirmations": [{k: v for k, v in asdict(c).items() if v is not None or k != "sampling"} for c in self.confirmations]}
        # 追加的選填欄位：沒有內容就不寫，舊格式的檔案存回去仍是原樣（feedback_id 也不變）
        if missing:
            out["snapshot_missing"] = missing
        if self.issues:
            out["issues"] = [{k: v for k, v in asdict(i).items() if v is not None or k not in ("system_value", "system_confidence", "target_stage", "field", "sampling")}
                             for i in self.issues]
        if self.job:
            out["job"] = self.job
        if self.exported_with:
            out["exported_with"] = self.exported_with
        return out


def parse_feedback(data: dict[str, Any], sample: Optional[str] = None) -> Feedback:
    """由 dict 建立回饋（補上修正單 id 與來源）。"""
    sample = data.get("sample") or sample or ""
    corrections, snaps = [], {}
    missing = {str(x) for x in (data.get("snapshot_missing") or [])}
    for n, c in enumerate(data.get("corrections", [])):
        c = dict(c)
        snap = {k: c.pop(k) for k in ("system_value", "system_confidence", "system_value_missing") if k in c}
        c.setdefault("source", CorrectionSource.USER.value)
        auto = "fb-" + _digest(sample, c.get("target_stage"), c.get("page_index"), c.get("element_id"), c.get("field"), c.get("new_value"), n)[:10]
        given = c.get("id")
        if given is None or not safe_id(given):  # 不受信任的 id（可能拿來組檔名）：換成內容雜湊
            c["id"] = auto if given is None else "fb-" + _digest(str(given), auto)[:10]
        cor = Correction.model_validate(c)
        corrections.append(cor)
        if given is not None and str(given) in missing:
            snap["system_value_missing"] = True
        if snap.get("system_value_missing"):
            snap = {"system_value_missing": True}
        if snap:
            snaps[cor.id] = snap
    comments = list(data.get("comments", []))
    if data.get("comment"):
        comments.insert(0, str(data["comment"]))
    fb = Feedback(
        sample=sample, corrections=corrections, snapshots=snaps,
        confirmations=[Confirmation(**{k: v for k, v in c.items() if k in Confirmation.__dataclass_fields__}) for c in data.get("confirmations", [])],
        page_ratings=[PageRating(**{k: v for k, v in r.items() if k in PageRating.__dataclass_fields__}) for r in data.get("page_ratings", [])],
        comments=comments, author=data.get("author", ""), created=data.get("created", ""), feedback_id=data.get("feedback_id", ""),
        issues=[FlaggedIssue(**{k: v for k, v in i.items() if k in FlaggedIssue.__dataclass_fields__}) for i in data.get("issues") or []],
        job=dict(data.get("job") or {}) if isinstance(data.get("job") or {}, dict) else {},
        exported_with=dict(data.get("exported_with") or {}) if isinstance(data.get("exported_with") or {}, dict) else {},
    )
    if "job_id" in fb.job and not safe_job_id(fb.job.get("job_id")):
        fb.job.pop("job_id")  # 不像工作編號（可能拿來組路徑）：丟掉
    if "filename" in fb.job:
        fb.job["filename"] = safe_filename(fb.job.get("filename"))
    if not safe_id(fb.feedback_id):
        fb.feedback_id = _digest(fb.to_dict())
    return fb


def load_feedback(path: Path, sample: Optional[str] = None) -> Feedback:
    return parse_feedback(json.loads(Path(path).read_text(encoding="utf-8")), sample)


# ====================================================================== 找系統當時的值


def _find_by_id(obj: Any, eid: str) -> Any:
    if isinstance(obj, BaseModel):
        if getattr(obj, "id", None) == eid:
            return obj
        for k in obj.__class__.model_fields:
            r = _find_by_id(getattr(obj, k), eid)
            if r is not None:
                return r
    elif isinstance(obj, (list, tuple)):
        for x in obj:
            r = _find_by_id(x, eid)
            if r is not None:
                return r
    return None


FIELD_ALIASES = {"font_family": ["font_family", "family"], "size": ["size", "page_width_pt"], "font_size": ["font_size", "size_pt"],
                 "alignment": ["alignment", "align"], "color": ["color"]}


def _find_field(obj: Any, names: list[str]) -> tuple[bool, Any]:
    """在 obj 與其子物件中找第一個名稱相符的欄位（廣度優先，最多 6 層）。

    先找真正的欄位（帶信心值的 Measured 在這裡），都找不到才用計算屬性（例如 TextLine.text）。"""
    for use_props in (False, True):
        queue = [obj]
        for _ in range(6):
            nxt = []
            for o in queue:
                if isinstance(o, BaseModel):
                    for n in names:
                        if n in o.__class__.model_fields or (use_props and isinstance(getattr(o.__class__, n, None), property)):
                            return True, getattr(o, n)
                    nxt.extend(getattr(o, k) for k in o.__class__.model_fields)
                elif isinstance(o, (list, tuple)):
                    nxt.extend(o)
            queue = nxt
            if not queue:
                break
    return False, None


_UNRESOLVED = {"resolved": False, "system_value": None, "system_confidence": None}


def _text_of(obj: Any) -> Optional[str]:
    """一個元素的整串文字：文字行（③，各樣式段接起來）、段落（⑤，各段字接起來）、文字框（各段落以換行接起來）。不是文字元素回 None。"""
    runs = getattr(obj, "runs", None)
    if isinstance(runs, list) and all(hasattr(r, "text") for r in runs):
        return "".join(str(r.text) for r in runs)
    paras = getattr(obj, "paragraphs", None)
    if isinstance(paras, list) and paras and all(_text_of(p) is not None for p in paras):
        return "\n".join(_text_of(p) for p in paras)
    return None


def _line_confidence(artifacts: Any, page: int, line: Any) -> Optional[float]:
    """③一行文字內容的信心值：影像產線用 text_confidence；擷取產線的文字是精確的，記 1.0。"""
    conf = getattr(line, "text_confidence", None)
    if isinstance(conf, (int, float)):
        return float(conf)
    try:
        if getattr(artifacts.elements[page].production_line, "value", None) == "extract":
            return 1.0
    except (AttributeError, IndexError, TypeError):
        pass
    return None


def _text_confidence(artifacts: Any, page: int, obj: Any, element_id: Optional[str]) -> Optional[float]:
    """文字的信心值：文字行直接取；段落或文字框（④⑤的編號）依④的 line_ids 找回③的行，取最低的。"""
    if hasattr(obj, "text_confidence"):
        return _line_confidence(artifacts, page, obj)
    try:
        lay = next(pl for pl in artifacts.layout.pages if pl.page_index == page)
        lines = {t.id: t for t in artifacts.elements[page].texts}
    except (AttributeError, IndexError, StopIteration, TypeError):
        return None
    paras = {p.id: p for p in lay.paragraphs}
    pids = [element_id] if element_id in paras else next((list(tb.paragraph_ids) for tb in lay.text_boxes if tb.id == element_id), [])
    confs = [_line_confidence(artifacts, page, lines[lid]) for pid in pids if pid in paras for lid in paras[pid].line_ids if lid in lines]
    confs = [c for c in confs if c is not None]
    return min(confs) if confs else None


def _element_value(artifacts: Any, page: int, element_id: Optional[str]) -> dict[str, Any]:
    """整個元素（網頁的「這個元素對／錯」）：信心值取⑦報告的元素信心值（網頁上顯示的那個），值取⑤的字（文字框）或元素種類。"""
    rep = getattr(artifacts, "report", None)
    if rep is None or not element_id:
        return dict(_UNRESOLVED)
    pages = sorted(rep.pages, key=lambda pr: pr.page_index != page)  # 先找指定的頁
    er = next((e for pr in pages for e in pr.elements if e.element_id == element_id), None)
    if er is None:
        return dict(_UNRESOLVED)
    obj = _find_by_id(artifacts.styled, element_id) if getattr(artifacts, "styled", None) is not None else None
    text = _text_of(obj) if obj is not None else None
    return {"resolved": True, "system_value": text if text is not None else er.kind, "system_confidence": float(er.confidence)}


def resolve_value(artifacts: Any, stage: int, field_name: str, element_id: Optional[str] = None, page_index: Optional[int] = None) -> dict[str, Any]:
    """在一次流水線結果（runner.RunArtifacts）中找出某階段某元素某欄位的值與信心值。
    文字（text）取整串字與文字信心值（見開頭「二」）；整個元素（element）取⑦報告的元素信心值。"""
    page = page_index or 0
    if field_name == "element":
        return _element_value(artifacts, page, element_id)
    try:
        root = {1: lambda: artifacts.doc, 2: lambda: artifacts.specs[page], 3: lambda: artifacts.elements[page],
                4: lambda: artifacts.layout, 5: lambda: artifacts.styled, 7: lambda: artifacts.report}.get(stage, lambda: None)()
    except (IndexError, AttributeError):
        root = None
    if root is None:
        return dict(_UNRESOLVED)
    obj = _find_by_id(root, element_id) if element_id else root
    if obj is None:
        return dict(_UNRESOLVED)
    if field_name == "text" and element_id:
        text = _text_of(obj)
        if text is not None:  # 不要只拿到第一個樣式段的字
            return {"resolved": True, "system_value": text, "system_confidence": _text_confidence(artifacts, page, obj, element_id)}
    ok, v = _find_field(obj, FIELD_ALIASES.get(field_name, [field_name]))
    if not ok:
        return dict(_UNRESOLVED)
    if isinstance(v, Measured):
        return {"resolved": True, "system_value": _jsonable(v.value), "system_confidence": float(v.confidence)}
    conf = getattr(obj, "confidence", None)
    return {"resolved": True, "system_value": _jsonable(v), "system_confidence": float(conf) if isinstance(conf, (int, float)) else None}


# ====================================================================== 回饋庫


class FeedbackStore:
    """回饋庫：root/<樣本路徑，斜線換成 __>/<feedback_id>.json。"""

    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def _dir(self, sample: str) -> Path:
        """樣本的目錄：斜線換成 __；名字是空的、. 或 .. 時前面加 _（樣本名可能來自別人交來的回饋包）。"""
        name = "".join(ch for ch in str(sample).replace("\\", "/").replace("/", "__") if ch >= " ")
        if name in ("", ".", ".."):
            name = "_" + name
        return inside(self.root, self.root / name)

    def add(self, fb: Feedback | dict, sample: Optional[str] = None) -> Path:
        if isinstance(fb, dict):
            fb = parse_feedback(fb, sample)
        if sample:
            fb.sample = sample
        if not fb.created:
            fb.created = _dt.datetime.now().isoformat(timespec="seconds")
        if not safe_id(fb.feedback_id):
            fb.feedback_id = _digest(fb.to_dict())
        d = self._dir(fb.sample)
        d.mkdir(parents=True, exist_ok=True)
        path = inside(d, d / f"{fb.feedback_id}.json")
        path.write_text(json.dumps(fb.to_dict(), ensure_ascii=False, indent=1, default=str), encoding="utf-8")
        return path

    def get(self, sample: str) -> list[Feedback]:
        d = self._dir(sample)
        if not d.exists():
            return []
        out = [load_feedback(f, sample) for f in sorted(d.glob("*.json"))]
        return sorted(out, key=lambda f: (f.created, f.feedback_id))

    def samples(self) -> list[str]:
        out = []
        for d in sorted(self.root.iterdir()):
            fbs = list(d.glob("*.json")) if d.is_dir() else []
            if fbs:
                out.append(load_feedback(fbs[0]).sample or d.name.replace("__", "/"))
        return out

    def all(self) -> list[Feedback]:
        return [fb for s in self.samples() for fb in self.get(s)]

    def import_sample_dir(self, sample_dir: Path) -> int:
        """把樣本目錄裡所有 .feedback.json 匯入回饋庫（同內容重複匯入不會重複）。回傳匯入幾份。"""
        from .runner import discover

        n = 0
        for s in discover(Path(sample_dir)):
            if s.feedback_path:
                self.add(load_feedback(s.feedback_path, s.key), s.key)
                n += 1
        return n

    def import_bundle(self, path: Path, samples_dir: Optional[Path] = None) -> Feedback:
        """匯入網頁匯出的回饋包（.mortise-feedback.zip）。samples_dir 有給時，另把原始檔與 .feedback.json 放進那個樣本目錄
        （之後可以 python -m mortise.eval run 那個目錄）。回傳匯入的回饋。"""
        b = read_bundle(path)
        # 回饋庫裡的樣本名與「同意後自動收進回饋庫」的相同（<工作編號>__<原檔名>）：同一份工作從兩個來源進來時，
        # 同一筆修正只算一次（見 to_annotations）。job_id 與檔名在 read_bundle 已檢查過（不會帶目錄或 ..）
        jid = str(b.feedback.job.get("job_id") or "")
        key = f"{jid}__{b.sample_name}" if jid else safe_filename(b.feedback.sample or b.sample_name)
        b.feedback.sample = key
        self.add(b.feedback, key)
        if samples_dir is not None and b.sample_bytes is not None:
            d = Path(samples_dir)
            d.mkdir(parents=True, exist_ok=True)
            inside(d, d / key).write_bytes(b.sample_bytes)
            inside(d, d / (Path(key).stem + ".feedback.json")).write_text(json.dumps(b.feedback.to_dict(), ensure_ascii=False, indent=1, default=str), encoding="utf-8")
        return b.feedback

    # ---- 標註資料
    def to_annotations(self, resolver: Optional[Callable[[str], Any]] = None, samples: Optional[Iterable[str]] = None) -> list[dict[str, Any]]:
        """把回饋轉成標註資料。resolver(樣本) 回傳該樣本的 RunArtifacts（找系統當時的值用），可省略。"""
        rows: list[dict[str, Any]] = []
        cache: dict[str, Any] = {}
        seen: set[tuple[str, str]] = set()
        seen_rows: dict[tuple, int] = {}  # 確認與標錯依內容去重：（樣本、種類、階段、頁、元素、欄位）→ rows 的位置
        user_values: dict[str, dict[tuple, Any]] = {}
        targeted: list[tuple] = []  # 指明階段與欄位的「錯」（快速檢查）：最後和同一目標的修正合併成一筆（見迴圈後面）

        def add_once(key: tuple, row: dict[str, Any]) -> None:
            """同一個確認或標錯從兩個來源進來時只算一次；後來的有信心值、先前的沒有時換成後來的。"""
            if key in seen_rows:
                i = seen_rows[key]
                if rows[i].get("system_confidence") is None and row.get("system_confidence") is not None:
                    rows[i] = row
                return
            seen_rows[key] = len(rows)
            rows.append(row)

        for s in (list(samples) if samples is not None else self.samples()):
            for fb in self.get(s):
                def system(stage, fld, eid, page, snap):
                    if snap and snap.get("system_value_missing"):
                        return {"resolved": False, "system_value": None, "system_confidence": None}
                    if snap and "system_value" in snap:
                        return {"resolved": True, "system_value": snap.get("system_value"), "system_confidence": snap.get("system_confidence")}
                    if resolver is None:
                        return {"resolved": False, "system_value": None, "system_confidence": None}
                    if s not in cache:
                        try:
                            cache[s] = resolver(s)
                        except Exception:  # noqa: BLE001
                            cache[s] = None
                    return resolve_value(cache[s], stage, fld, eid, page) if cache[s] is not None else {"resolved": False, "system_value": None, "system_confidence": None}

                for c in fb.corrections:
                    # 同一筆修正（同一個修正單 id）可能從兩個來源進來（同意後收進回饋庫的、使用者自己匯出的回饋包）：只算一次
                    if (s, c.id) in seen:
                        continue
                    seen.add((s, c.id))
                    sv = system(c.target_stage, c.field, c.element_id, c.page_index, fb.snapshots.get(c.id))
                    target = (c.target_stage, c.page_index, c.element_id, c.field)
                    # 同一個欄位改第二次時，「系統當時的值」其實是使用者上一次改的值（信心值 1.0），不是系統的判斷：標出來，校準時不算
                    was_user = target in user_values.get(s, {}) and _jsonable(user_values[s][target]) == sv.get("system_value")
                    user_values.setdefault(s, {})[target] = c.new_value
                    extra: dict[str, Any] = {"system_was_user": True} if was_user else {}
                    corrected = True
                    if c.field == "corners" and isinstance(sv.get("system_value"), dict):
                        # 四角：system_value 是第一次自動偵測的快照（api/jobs.corners_snapshot）。使用者的四角和系統的差在容許範圍內
                        # （within_tolerance）＝使用者其實是確認了系統的四角（例如網頁上直接按「套用」），校準時當成「沒改」。
                        # 同一頁第二次以後的拖曳（有 previous_user_corners）和第一次比的是同一個系統判斷：標成重複，校準時不算。
                        snap_v = sv["system_value"]
                        if snap_v.get("within_tolerance") is True:
                            corrected = False
                            extra["within_tolerance"] = True
                        if snap_v.get("previous_user_corners") is not None:
                            extra["system_was_user"] = True
                            extra["repeat_of_auto"] = True
                    rows.append({"sample": s, "page_index": c.page_index, "stage": c.target_stage, "element_id": c.element_id, "field": c.field,
                                 **sv, "correct_value": _jsonable(c.new_value), "corrected": corrected, "kind": "correction",
                                 "feedback_id": fb.feedback_id, "instruction": c.instruction, **extra})
                for c in fb.confirmations:
                    snap = {"system_value": c.system_value, "system_confidence": c.system_confidence} if c.system_value is not None or c.system_confidence is not None else None
                    sv = system(c.target_stage, c.field, c.element_id, c.page_index, snap)
                    add_once((s, "confirmation", c.target_stage, c.page_index, c.element_id, c.field),
                             {"sample": s, "page_index": c.page_index, "stage": c.target_stage, "element_id": c.element_id, "field": c.field,
                              **sv, "correct_value": sv["system_value"], "corrected": False, "kind": "confirmation",
                              "feedback_id": fb.feedback_id, "instruction": c.comment, **({"sampling": dict(c.sampling)} if c.sampling else {})})
                for i in fb.issues:  # 「這個元素是錯的」：元素層級的負面資料（和確認同一個階段與欄位，校準時可以一起看）
                    if i.target_stage is not None and i.field and i.correct is False:
                        # 2026-12 追加（快速檢查）：指明了階段與欄位的「錯」，標註資料就用那個階段與欄位（見開頭「五」）
                        snap = {"system_value": i.system_value, "system_confidence": i.system_confidence} if i.system_value is not None or i.system_confidence is not None else None
                        sv = system(int(i.target_stage), str(i.field), i.element_id, i.page_index, snap)
                        key = (s, "flag", int(i.target_stage), i.page_index, i.element_id, str(i.field))
                        add_once(key, {"sample": s, "page_index": i.page_index, "stage": int(i.target_stage), "element_id": i.element_id, "field": str(i.field),
                                       **sv, "correct_value": None, "corrected": True, "kind": "flag", "feedback_id": fb.feedback_id,
                                       "instruction": "、".join(i.tags) + (f"：{i.comment}" if i.comment else ""), **({"sampling": dict(i.sampling)} if i.sampling else {})})
                        targeted.append(key)
                        continue
                    if not is_element_flag(i):
                        continue
                    snap = {"system_value": i.system_value, "system_confidence": i.system_confidence} if i.system_value is not None or i.system_confidence is not None else None
                    sv = system(4, "element", i.element_id, i.page_index, snap)
                    add_once((s, "flag", 4, i.page_index, i.element_id, "element"),
                             {"sample": s, "page_index": i.page_index, "stage": 4, "element_id": i.element_id, "field": "element",
                              **sv, "correct_value": None, "corrected": True, "kind": "flag", "feedback_id": fb.feedback_id,
                              "instruction": "、".join(i.tags) + (f"：{i.comment}" if i.comment else "")})
        if targeted:
            rows = _merge_targeted_flags(rows, seen_rows, targeted)
        return rows

    def write_annotations(self, path: Path, resolver: Optional[Callable[[str], Any]] = None) -> int:
        rows = self.to_annotations(resolver)
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with Path(path).open("w", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False, default=str) + "\n")
        return len(rows)


def merge_feedback(fbs: Iterable[Feedback]) -> Feedback:
    """把同一個樣本的多份回饋合成一份（依內容去重）：修正依修正單 id；確認、評分、標記、意見依內容。
    同一份工作從兩個來源進來（同意後自動收的、使用者匯出的回饋包）時，評分與標記不會算兩次。"""
    fbs = list(fbs)
    out = Feedback(sample=fbs[0].sample if fbs else "")
    seen: set = set()

    def once(key: Any) -> bool:
        k = json.dumps(key, sort_keys=True, ensure_ascii=False, default=str)
        if k in seen:
            return False
        seen.add(k)
        return True

    for fb in fbs:
        for c in fb.corrections:
            if once(("c", c.id)):
                out.corrections.append(c)
                if c.id in fb.snapshots:
                    out.snapshots[c.id] = fb.snapshots[c.id]
            elif c.id in fb.snapshots and out.snapshots.get(c.id, {}).get("system_value_missing") and "system_value" in fb.snapshots[c.id]:
                out.snapshots[c.id] = fb.snapshots[c.id]  # 另一個來源有系統當時的值：用有的那個
        for c in fb.confirmations:
            if once(("k", c.target_stage, c.page_index, c.element_id, c.field)):
                out.confirmations.append(c)
            elif c.system_confidence is not None:  # 另一個來源有信心值：用有的那個
                for n, x in enumerate(out.confirmations):
                    if (x.target_stage, x.page_index, x.element_id, x.field) == (c.target_stage, c.page_index, c.element_id, c.field) and x.system_confidence is None:
                        out.confirmations[n] = c
        for r in fb.page_ratings:
            if once(("r", r.page_index, float(r.score), float(r.max_score), r.comment or "")):
                out.page_ratings.append(r)
        for i in fb.issues:
            if once(("i", i.page_index, i.element_id, sorted(i.tags), i.comment, i.correct)):
                out.issues.append(i)
        for t in fb.comments:
            if once(("t", t)):
                out.comments.append(t)
        out.job = out.job or dict(fb.job)
        out.exported_with = out.exported_with or dict(fb.exported_with)
        out.author = out.author or fb.author
        out.created = min([x for x in (out.created, fb.created) if x], default="")
    out.feedback_id = _digest({k: v for k, v in out.to_dict().items() if k != "feedback_id"})
    return out


def read_annotations(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]


def correction_stats(annotations: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """每個（階段、欄位）被看過幾次、被修正幾次、修正比例。鍵為 "階段:欄位"。"""
    out: dict[str, dict[str, Any]] = {}
    for r in annotations:
        k = f"{r['stage']}:{r['field']}"
        d = out.setdefault(k, {"stage": r["stage"], "field": r["field"], "reviewed": 0, "corrected": 0})
        d["reviewed"] += 1
        d["corrected"] += int(bool(r["corrected"]))
    for d in out.values():
        d["correction_ratio"] = d["corrected"] / d["reviewed"] if d["reviewed"] else None
    return dict(sorted(out.items(), key=lambda kv: -(kv[1]["correction_ratio"] or 0)))


# ====================================================================== 工作目錄 → 回饋；回饋包


def job_feedback_records(job_dir: Path) -> list[dict[str, Any]]:
    """工作目錄 feedback/ 裡使用者送出的回饋（POST /api/jobs/{id}/feedback 存的檔案），依時間排序。
    每筆加上 id（檔名）與 created（ISO 時間）。不是回饋的檔案（例如修正單的快照）略過。"""
    folder = Path(job_dir) / "feedback"
    out = []
    for f in sorted(folder.glob("*.json")) if folder.is_dir() else []:
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(d, dict) or "received_at" not in d or not any(k in d for k in ("rating", "comment", "tags", "correct")):
            continue
        t = d.get("received_at")
        created = _dt.datetime.fromtimestamp(float(t)).isoformat(timespec="seconds") if isinstance(t, (int, float)) else str(t or "")
        order = float(t) if isinstance(t, (int, float)) else 0.0
        out.append((order, {"id": f.stem, "created": created, **{k: d.get(k) for k in ("rating", "page", "element_id", "correct", "comment")},
                            "tags": list(d.get("tags") or [])}))
    return [r for _, r in sorted(out, key=lambda x: (x[0], x[1]["created"], x[1]["id"]))]  # 依收到的時間（到小數秒）排序


def correction_snapshots(*sources: Path) -> dict[str, dict[str, Any]]:
    """從檔案裡找「系統當時的值」快照：修正單 id → {"system_value", "system_confidence"}。
    接受 .json（單一修正、修正清單、或有 "corrections" 清單的回饋檔）與 .jsonl（每行一筆修正）；目錄就讀裡面的這兩種檔。
    只收有 id 而且有 system_value 的項目；後讀到的不覆蓋先讀到的（先給的來源優先）。"""
    out: dict[str, dict[str, Any]] = {}

    def take(item: Any) -> None:
        if isinstance(item, dict) and item.get("id") and "system_value" in item and item["id"] not in out:
            out[item["id"]] = {"system_value": item.get("system_value"), "system_confidence": item.get("system_confidence")}

    def walk(obj: Any) -> None:
        if isinstance(obj, list):
            for x in obj:
                take(x)
        elif isinstance(obj, dict):
            take(obj)
            for x in obj.get("corrections", []) or []:
                take(x)

    for src in sources:
        src = Path(src)
        files = sorted(list(src.glob("*.json")) + list(src.glob("*.jsonl"))) if src.is_dir() else ([src] if src.exists() else [])
        for f in files:
            try:
                text = f.read_text(encoding="utf-8")
                if f.suffix == ".jsonl":
                    for line in text.splitlines():
                        if line.strip():
                            walk(json.loads(line))
                else:
                    walk(json.loads(text))
            except (OSError, ValueError):
                continue
    return out


def feedback_from_job(sample: str, records: list[dict[str, Any]], corrections: list[Correction], snapshots: dict[str, dict[str, Any]],
                      job: Optional[dict[str, Any]] = None, exported_with: Optional[dict[str, Any]] = None, created: str = "",
                      resolver: Optional[Callable[[int, str, Optional[str], Optional[int]], dict[str, Any]]] = None) -> Feedback:
    """把一份工作的評分、意見、標籤與修正單整理成一份回饋（mortise.feedback/1）。
    轉法與 api/jobs.py 收進回饋庫時相同（評分 → page_ratings；「這個元素是對的」→ confirmations；意見 → comments），
    另外把標籤與「這個元素是錯的」存成結構化的 issues。修正單沒有系統當時的值時記進 snapshot_missing。
    resolver(階段, 欄位, 元素編號, 頁) 回傳 resolve_value 的結果：有給時，「這個元素是對的／錯的」記下元素當時的值與信心值
    （校準要「看過但沒改」的資料，見開頭「四」）。"""

    def snap(eid: Optional[str], page_index: int) -> dict[str, Any]:
        if resolver is None or not eid:
            return {}
        try:
            r = resolver(4, "element", eid, page_index)
        except Exception:  # noqa: BLE001 —— 查不到不影響匯出
            return {}
        return {"system_value": r.get("system_value"), "system_confidence": r.get("system_confidence")} if r.get("resolved") else {}

    comments: list[str] = []
    ratings: list[PageRating] = []
    confirms: list[Confirmation] = []
    issues: list[FlaggedIssue] = []
    for r in records:
        page_index = (r.get("page") or 1) - 1
        if r.get("comment"):
            comments.append(str(r["comment"]))
        if r.get("tags"):
            comments.append("標籤：" + "、".join(r["tags"]))
        if r.get("rating") is not None:
            ratings.append(PageRating(page_index, float(r["rating"]), 5.0, r.get("comment") or ""))
        if r.get("element_id") and r.get("correct") is True:
            confirms.append(Confirmation(target_stage=4, field="element", element_id=r["element_id"], page_index=page_index, comment=r.get("comment") or "",
                                         **snap(r["element_id"], page_index)))
        if r.get("tags") or r.get("correct") is False:
            extra = snap(r.get("element_id"), page_index) if r.get("correct") is not True else {}  # 被標錯或被回報的元素
            issues.append(FlaggedIssue(page_index if (r.get("page") or r.get("element_id")) else None, r.get("element_id"), list(r.get("tags") or []),
                                       r.get("comment") or "", r.get("correct"), **extra))
    latest: dict[Optional[int], PageRating] = {}
    for r in ratings:  # 同一頁評了好幾次（網頁上改分數）：以最新一次為準（records 依時間排序）
        latest.pop(r.page_index, None)
        latest[r.page_index] = r
    ratings = list(latest.values())
    cors, snaps = [], {}
    for c in corrections:
        if c.source != CorrectionSource.USER:
            continue
        cors.append(c)
        snaps[c.id] = snapshots.get(c.id) or {"system_value_missing": True}
    fb = Feedback(sample=sample, corrections=cors, snapshots=snaps, confirmations=confirms, page_ratings=ratings, comments=comments,
                  author="user", created=created, issues=issues, job=dict(job or {}), exported_with=dict(exported_with or {}))
    fb.feedback_id = _digest({k: v for k, v in fb.to_dict().items() if k != "exported_with"})
    return fb


BUNDLE_SUFFIX = ".mortise-feedback.zip"


def bundle_readme(filename: str, fb: Feedback, has_report: bool) -> str:
    stem = Path(filename).stem
    n_missing = sum(1 for c in fb.corrections if fb.snapshots.get(c.id, {}).get("system_value_missing"))
    n_seen = sum(1 for c in fb.confirmations if c.system_confidence is not None)
    n_flag = sum(1 for i in fb.issues if is_element_flag(i) and i.system_confidence is not None)
    lines = [
        "Mortise 回饋包",
        "=" * 14,
        "",
        f"這是你在 Mortise 處理「{filename}」時留下的評價與修改，連同原始檔一起打包。這是你自己的資料，",
        "可以留著、交給開發者，或拿來評測新版本的引擎。",
        "",
        "裡面有什麼",
        "----------",
        f"- sample/{filename}：你上傳的原始檔。",
        f"- sample/{stem}.feedback.json：你的評分（{len(fb.page_ratings)} 筆）、修正（{len(fb.corrections)} 筆）、"
        f"標記（{len(fb.issues)} 筆）與意見。修正記著系統當時給的值與信心值"
        + (f"（其中 {n_missing} 筆當時沒有記下，這幾筆不能拿來校準）" if n_missing else "") + "；"
        f"「這個元素是對的」{n_seen} 筆、「這個元素有錯」（含對元素的回報錯誤）{n_flag} 筆記著元素當時的信心值。",
        "  校準信心值要兩種資料都有：你改掉或標錯的，以及你看過、確認是對的；只有其中一種時程式會拒絕建表。",
        "- report.json：還原度報告（每個欄位是精確擷取、量測、AI、生成還是你指定的，以及⑦驗證的分數）。" if has_report
        else "- （沒有 report.json：匯出時這份工作還沒處理完，或處理失敗。）",
        "",
        "怎麼用（在 Mortise 的原始碼目錄執行）",
        "--------------------------------------",
        "1. 解壓縮後，用目前的引擎重跑一次、打分數：",
        "     python -m mortise.eval run 解壓目錄/sample --out 評測結果",
        "2. 收進回饋庫，轉成標註資料，再建信心值校準表（資料夠多時才會建，不夠會說明還差多少）：",
        f"     python -m mortise.eval feedback-import {stem}{BUNDLE_SUFFIX} --store 回饋庫",
        "     python -m mortise.eval annotations --store 回饋庫 --out 標註.jsonl",
        "     python -m mortise.eval calibrate 標註.jsonl",
        "   （元素層級的校準：calibrate 標註.jsonl --field element）",
        "3. 你改過的文字可以變成文字辨識的訓練資料（只收你勾了同意的工作；確定是自己的資料時加 --include-unconsented）：",
        f"     python -m mortise.eval ocr-dataset --from-feedback {stem}{BUNDLE_SUFFIX} --out 訓練資料",
        "",
        "詳細說明見原始碼裡的 docs/training.md。",
        "",
    ]
    return "\n".join(lines)


def write_bundle(dest: Path, sample_file: Path, filename: str, fb: Feedback, report: Optional[dict[str, Any]] = None) -> Path:
    """寫出回饋包（zip，格式見開頭「三之一」）。"""
    import zipfile

    name = Path(filename).name or Path(sample_file).name
    stem = Path(name).stem
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("README.txt", bundle_readme(name, fb, report is not None))
        if report is not None:
            z.writestr("report.json", json.dumps(report, ensure_ascii=False, indent=1, default=str))
        z.write(sample_file, f"sample/{name}")
        z.writestr(f"sample/{stem}.feedback.json", json.dumps(fb.to_dict(), ensure_ascii=False, indent=1, default=str))
    return dest


@dataclass
class Bundle:
    feedback: Feedback
    sample_name: str
    sample_bytes: Optional[bytes]
    report: Optional[dict[str, Any]]


def read_bundle(path: Path) -> Bundle:
    """讀回饋包。只讀約定的幾個檔（不解壓整包、不信任 zip 裡的路徑）。"""
    import zipfile

    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        fbs = [n for n in names if n.startswith("sample/") and n.endswith(".feedback.json") and n.count("/") == 1]
        if not fbs:
            raise ValueError("這不是 Mortise 的回饋包：找不到 sample/*.feedback.json")
        data = json.loads(z.read(fbs[0]).decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("回饋檔的內容不是 JSON 物件")
        if data.get("schema") not in (None, SCHEMA):
            raise ValueError(f"回饋格式不是 {SCHEMA}：{data.get('schema')}")
        stem = fbs[0][len("sample/"):-len(".feedback.json")]
        samples = [n for n in names if n.startswith("sample/") and n.count("/") == 1 and not n.endswith(".feedback.json")
                   and Path(n).stem == stem]
        job = data.get("job") if isinstance(data.get("job"), dict) else {}
        sample_name = safe_filename(Path(samples[0]).name if samples else (job.get("filename") or stem))
        sample_bytes = z.read(samples[0]) if samples else None
        report = json.loads(z.read("report.json").decode("utf-8")) if "report.json" in names else None
    return Bundle(parse_feedback(data), sample_name, sample_bytes, report)


# ====================================================================== 套用回饋


def apply_feedback(pipe: Any, fb: Feedback | list[Feedback]) -> FidelityReport:
    """把回饋中的修正單送進 Pipeline 重跑（已加入過的同 id 修正單不重複加入）。
    只收來源是使用者的修正單（parse_feedback 沒寫來源時預設就是使用者）；寫明是 AI、驗證等其他來源的不改成使用者、
    略過並記一筆警告：不然它會被當成你的修正上鎖，繞過「②到⑤只收使用者修正」的檢查（審查 F7）。"""
    fbs = fb if isinstance(fb, list) else [fb]
    have = {c.id for c in pipe.corrections}
    new = []
    skipped = 0
    for f in fbs:
        for c in f.corrections:
            if c.id in have:
                continue
            if c.source != CorrectionSource.USER:
                skipped += 1
                continue
            new.append(c)
            have.add(c.id)
    if skipped:
        import logging

        logging.getLogger(__name__).warning("回饋裡有 %d 張不是使用者的修正單，已略過（不當成你的修正）。", skipped)
    if new:
        pipe.add_corrections(new)
    return pipe.run()


# ====================================================================== 信心值校準


@dataclass
class CalibrationBin:
    lo: float
    hi: float
    n: int
    mean_confidence: Optional[float]
    accuracy: Optional[float]  # 沒有被修正的比例


@dataclass
class CalibrationTable:
    bins: list[CalibrationBin]
    n_total: int
    sufficient: bool
    reason: str
    ece: Optional[float]  # 期望校準誤差（加權平均 |信心值 − 可靠度|）
    knots_x: list[float] = field(default_factory=list)  # 內插節點：平均信心值
    knots_y: list[float] = field(default_factory=list)  # 單調化後的可靠度
    scope: str = "all"

    def calibrate(self, confidence: float) -> float:
        """原始信心值 → 校準後信心值；資料不足時原樣交回。"""
        if not self.sufficient or not self.knots_x:
            return float(confidence)
        return float(np.interp(float(confidence), self.knots_x, self.knots_y))

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _pav(y: list[float], w: list[float]) -> list[float]:
    """加權的相鄰違反合併法：讓序列單調不減。"""
    blocks = [[yi, wi, 1] for yi, wi in zip(y, w)]
    i = 0
    while i < len(blocks) - 1:
        if blocks[i][0] > blocks[i + 1][0] + 1e-12:
            a, b = blocks[i], blocks[i + 1]
            tw = a[1] + b[1]
            blocks[i] = [(a[0] * a[1] + b[0] * b[1]) / tw, tw, a[2] + b[2]]
            del blocks[i + 1]
            i = max(i - 1, 0)
        else:
            i += 1
    out = []
    for v, _, n in blocks:
        out.extend([v] * n)
    return out


def build_calibration(pairs: Iterable[tuple[float, bool]], params: dict | None = None, scope: str = "all") -> CalibrationTable:
    """pairs：（系統信心值、是否正確（沒被修正））。"""
    p = _p(params)
    data = [(float(c), bool(ok)) for c, ok in pairs if c is not None]
    nb = int(p["calib_bins"])
    edges = np.linspace(0.0, 1.0, nb + 1)
    bins = []
    for k in range(nb):
        lo, hi = float(edges[k]), float(edges[k + 1])
        sel = [(c, ok) for c, ok in data if (lo <= c < hi) or (k == nb - 1 and c == 1.0)]
        bins.append(CalibrationBin(lo, hi, len(sel), float(np.mean([c for c, _ in sel])) if sel else None,
                                   float(np.mean([ok for _, ok in sel])) if sel else None))
    n = len(data)
    valid = [b for b in bins if b.n >= p["calib_min_per_bin"]]
    if n < p["calib_min_total"]:
        return CalibrationTable(bins, n, False, f"樣本不足：只有 {n} 筆，至少需要 {p['calib_min_total']} 筆才建校準表。", None, scope=scope)
    if len(valid) < p["calib_min_bins"]:
        return CalibrationTable(bins, n, False, f"有效分箱不足：只有 {len(valid)} 箱達到每箱 {p['calib_min_per_bin']} 筆（信心值太集中）。", None, scope=scope)
    n_ok = sum(1 for _, ok in data if ok)
    if min(n_ok, n - n_ok) < p["calib_min_each"]:
        which = "沒被修正（看過、確認是對的）" if n_ok < n - n_ok else "被修正（改掉或標錯）"
        return CalibrationTable(bins, n, False, f"選擇偏差：{n} 筆裡「{which}」的只有 {min(n_ok, n - n_ok)} 筆，兩種各至少需要 {p['calib_min_each']} 筆。"
                                "只看到被改掉的（或只看到對的），會把任何信心值都校準成 0（或 1）；要同時收「看過但沒改」的資料。", None, scope=scope)
    ece = sum(b.n * abs(b.mean_confidence - b.accuracy) for b in bins if b.n) / n
    ys = _pav([b.accuracy for b in valid], [b.n for b in valid])
    return CalibrationTable(bins, n, True, "", float(ece), [b.mean_confidence for b in valid], [float(y) for y in ys], scope)


def calibration_from_annotations(annotations: list[dict[str, Any]], stage: Optional[int] = None, field_name: Optional[str] = None,
                                 params: dict | None = None, weighting: str = "auto") -> CalibrationTable:
    """由標註資料建校準表（python -m mortise.eval calibrate 用的就是這個）。
    weighting（2026-12 追加）："auto"：資料裡有快速檢查的抽題資訊（sampling）時，用設計權重（label_design_weights 的 combined：
    每筆標註代表幾個元素），scope 後面加 :weighted；沒有抽題資訊的資料和以前完全一樣（不加權）。"none"：一律不加權。
    輸出格式不變。為什麼要加權、差多少，見開頭「五」。"""
    rows = [r for r in annotations if r.get("system_confidence") is not None and not r.get("system_was_user") and (stage is None or r["stage"] == stage)
            and (field_name is None or r["field"] == field_name)]
    scope = "all" if stage is None and field_name is None else f"{stage if stage is not None else '*'}:{field_name or '*'}"
    if weighting not in ("auto", "none"):
        raise ValueError(f"不認得的 weighting：{weighting}（可用 auto、none）")
    if weighting == "auto" and any(isinstance(r.get("sampling"), dict) and r["sampling"].get("method") for r in rows):
        w = label_design_weights(rows, "combined")
        return build_weighted_calibration([(r["system_confidence"], not r["corrected"], wi) for r, wi in zip(rows, w) if wi is not None], params, scope + ":weighted")
    return build_calibration([(r["system_confidence"], not r["corrected"]) for r in rows], params, scope)


# ====================================================================== 五、快速檢查（2026-12 追加）


def _merge_targeted_flags(rows: list[dict[str, Any]], seen_rows: dict[tuple, int], targeted: list[tuple]) -> list[dict[str, Any]]:
    """快速檢查的「錯」（指明階段與欄位的 issue）和同一個目標的修正（使用者打了正確的字，套用後的修正單或還沒套用的修正）
    是同一個判斷：只留修正那一筆，把抽題方式（sampling）搬過去，免得校準時同一個錯誤算兩次。
    頁面尺寸（size）的修正是整份文件的（沒有頁碼），比對時不看頁碼。"""

    def tkey(r: dict[str, Any]) -> tuple:
        return (r["sample"], r["stage"], None if r["field"] == "size" else r.get("page_index"), r.get("element_id"), r["field"])

    corr: dict[tuple, int] = {}
    for n, r in enumerate(rows):
        if r.get("kind") == "correction":
            corr.setdefault(tkey(r), n)  # 同一個目標改了好幾次：第一次才是對系統判斷的修正
    drop: set[int] = set()
    for key in targeted:
        i = seen_rows.get(key)
        if i is None or i in drop:
            continue
        flag = rows[i]
        j = corr.get(tkey(flag))
        if j is None:
            continue
        c = rows[j]
        if flag.get("sampling") and not c.get("sampling"):
            c["sampling"] = flag["sampling"]
        if c.get("system_confidence") is None and flag.get("system_confidence") is not None:
            c.update({"resolved": flag.get("resolved", True), "system_value": flag.get("system_value"), "system_confidence": flag.get("system_confidence")})
        c["flagged"] = True
        drop.add(i)
    return [r for n, r in enumerate(rows) if n not in drop]


LABELS_SCHEMA = "mortise.labels/1"
LABELS_FILE = Path("labels") / "labels.json"  # 工作目錄裡快速檢查的回答（隨工作在保留期限後刪除）
LABEL_TAGS = {"text": "text_wrong", "role": "role_wrong"}  # 「錯」的標籤（依欄位）


def job_labels(job_dir: Path) -> dict[str, Any]:
    """工作目錄裡快速檢查的回答（api/labeling.py 寫的 labels/labels.json）；沒有就回空的。"""
    try:
        data = json.loads((Path(job_dir) / LABELS_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _value_key(v: Any) -> str:
    return json.dumps(_jsonable(v), sort_keys=True, ensure_ascii=False, default=str)


def label_correction_key(page_index: Optional[int], element_id: Optional[str], field_name: str, value: Any) -> tuple:
    """判斷一筆快速檢查的修正是不是已經套用（工作的修正單裡有同一頁、同一元素、同一欄位、同一個值的使用者修正）。"""
    return (page_index, element_id, field_name, _value_key(value))


def labels_feedback_items(labels: dict[str, Any], applied: Iterable[Correction] = ()) -> dict[str, Any]:
    """快速檢查的回答 → 回饋格式（mortise.feedback/1）的項目：
      「對」→ confirmations（附系統值與信心值快照、抽題方式 sampling）；
      「錯」→ issues（correct = false、target_stage 與 field、快照、sampling；標籤 text_wrong 或 role_wrong）；
      「錯」而且使用者給了正確答案（打了字、選了角色）→ 另外一張使用者修正單（信心值 1.0）。
    已經套用的修正（applied 裡有同一頁、同一元素、同一欄位、同一個值的使用者修正）不再列：它已經在工作的修正單裡。
    「跳過」不變成任何資料。回傳 {"confirmations": [dict], "issues": [dict], "corrections": [Correction], "snapshots": {修正單 id: 快照}}。"""
    done = {label_correction_key(c.page_index, c.element_id, c.field, c.new_value) for c in applied
            if getattr(c.source, "value", c.source) == CorrectionSource.USER.value}
    confs: list[dict[str, Any]] = []
    issues: list[dict[str, Any]] = []
    pending: list[Correction] = []
    snaps: dict[str, dict[str, Any]] = {}
    for a in labels.get("answers") or []:
        q = a.get("question") if isinstance(a, dict) else None
        ans = a.get("answer") if isinstance(a, dict) else None
        if not isinstance(q, dict) or ans not in ("right", "wrong") or q.get("target_stage") is None or not q.get("field"):
            continue
        stage, fld = int(q["target_stage"]), str(q["field"])
        samp = {**(q.get("sampling") or {}), "source": "quick_label", "question_id": q.get("id"), "kind": q.get("kind"), "answer_id": a.get("answer_id")}
        page, eid = q.get("page_index"), q.get("element_id")
        snap = {"system_value": q.get("system_value"), "system_confidence": q.get("confidence")}
        if ans == "right":
            confs.append({k: v for k, v in asdict(Confirmation(target_stage=stage, field=fld, element_id=eid, page_index=page, sampling=samp, **snap)).items()})
            continue
        issues.append(asdict(FlaggedIssue(page_index=page, element_id=eid, tags=[LABEL_TAGS.get(fld, "other")], correct=False,
                                          target_stage=stage, field=fld, sampling=samp, **snap)))
        value = a.get("value")
        if value is None or (isinstance(value, str) and not value.strip()) or _value_key(value) == _value_key(q.get("system_value")):
            continue  # 說錯了但沒給答案（或給的和系統一樣）：只記「錯」
        if label_correction_key(page, eid, fld, value) in done:
            continue
        cid = "lbl-" + _digest(q.get("id"), fld, value)[:10]
        pending.append(Correction(id=cid, target_stage=stage, page_index=page, element_id=eid, field=fld, new_value=value, source=CorrectionSource.USER))
        snaps[cid] = dict(snap)
    return {"confirmations": confs, "issues": issues, "corrections": pending, "snapshots": snaps}


def is_label_item(item: Any) -> bool:
    """回饋檔裡的一筆確認或標錯是不是快速檢查來的（sampling.source = quick_label）。"""
    return isinstance(item, dict) and isinstance(item.get("sampling"), dict) and item["sampling"].get("source") == "quick_label"


def add_job_labels(fb: Feedback, job_dir: Path) -> Feedback:
    """把工作目錄裡快速檢查的回答併進一份回饋（匯出回饋包時用：api/feedback_api.py 的 _job_feedback 在 feedback_from_job 之後呼叫）。
    還沒套用的修正也放進去（id 以 lbl- 開頭，附系統值快照）；已經套用的在 fb.corrections 裡（來自工作的修正單），不重複。
    同一筆確認或標錯已經在 fb 裡（依抽題的 question_id 與 answer_id）就不重複加。feedback_id 依內容重算。"""
    items = labels_feedback_items(job_labels(job_dir), fb.corrections)
    have = {(c.sampling or {}).get("answer_id") for c in fb.confirmations} | {(i.sampling or {}).get("answer_id") for i in fb.issues}
    for c in items["confirmations"]:
        if c["sampling"].get("answer_id") not in have:
            fb.confirmations.append(Confirmation(**c))
    for i in items["issues"]:
        if i["sampling"].get("answer_id") not in have:
            fb.issues.append(FlaggedIssue(**i))
    ids = {c.id for c in fb.corrections}
    for c in items["corrections"]:
        if c.id not in ids:
            fb.corrections.append(c)
            fb.snapshots[c.id] = items["snapshots"][c.id]
    fb.feedback_id = ""
    fb.feedback_id = _digest({k: v for k, v in fb.to_dict().items() if k != "exported_with"})
    return fb


def _equal_count_edges(confs: list[float], n_bins: int) -> list[float]:
    """等量分箱的邊界：把信心值由小到大排好、切成筆數差不多的 n_bins 段，邊界放在相鄰兩個不同的值中間（一樣的值不拆開）。
    回傳 [0.0, …, 1.0]；值都一樣時只有一箱。"""
    xs = sorted(float(c) for c in confs)
    edges = [0.0]
    for k in range(1, max(1, n_bins)):
        i = round(k * len(xs) / n_bins)
        while 0 < i < len(xs) and xs[i] == xs[i - 1]:
            i += 1  # 一樣的值放在同一箱
        if 0 < i < len(xs):
            mid = (xs[i - 1] + xs[i]) / 2.0
            if mid > edges[-1]:
                edges.append(mid)
    edges.append(1.0)
    return edges


def build_weighted_calibration(items: Iterable[tuple[float, bool, float]], params: dict | None = None, scope: str = "all") -> CalibrationTable:
    """加權版的 build_calibration：items 是（系統信心值、是否正確、權重）。權重是「這一筆代表幾個元素」（label_design_weights）：
    各箱的平均信心值與可靠度用加權平均，ECE 與 PAV 也用權重；「夠不夠」的門檻（總數、每箱、對錯各幾筆）看實際筆數（不看權重）。
    分箱：先用 calib_bins 個等寬的箱（和 build_calibration 一樣）。信心值太集中時——有效的箱不到 calib_min_bins 個，或有一箱裝了
    超過 calib_max_bin_share 的資料——改用等量分箱（每箱筆數差不多，至少 2 × calib_min_per_bin 筆），scope 後面加 :quantile。
    為什麼：文字辨識的信心值常常擠在 0.95 以上（合成掃描 3 頁 90 行：中位數 0.9997，68 筆標註有 65 筆落在 0.9 到 1.0 那一箱，
    等寬分箱建不出表；2026-12-06）。輸出格式與 build_calibration 相同（等量分箱時箱數與邊界不是固定的）。"""
    p = _p(params)
    data = [(float(c), bool(ok), float(w)) for c, ok, w in items if c is not None and w is not None and float(w) > 0]
    n = len(data)

    def make(edges: list[float]) -> tuple[list[CalibrationBin], list[float]]:
        bins, weights = [], []
        for k in range(len(edges) - 1):
            lo, hi = float(edges[k]), float(edges[k + 1])
            sel = [(c, ok, w) for c, ok, w in data if (lo <= c < hi) or (k == len(edges) - 2 and c == hi)]
            wsum = sum(w for _, _, w in sel)
            bins.append(CalibrationBin(lo, hi, len(sel), float(sum(c * w for c, _, w in sel) / wsum) if sel else None,
                                       float(sum(ok * w for _, ok, w in sel) / wsum) if sel else None))
            weights.append(wsum)
        return bins, weights

    bins, weights = make([float(e) for e in np.linspace(0.0, 1.0, int(p["calib_bins"]) + 1)])
    if n < p["calib_min_total"]:
        return CalibrationTable(bins, n, False, f"樣本不足：只有 {n} 筆，至少需要 {p['calib_min_total']} 筆才建校準表。", None, scope=scope)
    valid = [(b, w) for b, w in zip(bins, weights) if b.n >= p["calib_min_per_bin"]]
    if len(valid) < p["calib_min_bins"] or max(b.n for b in bins) > float(p["calib_max_bin_share"]) * n:
        n_bins = max(int(p["calib_min_bins"]), min(int(p["calib_bins"]), n // (2 * max(1, int(p["calib_min_per_bin"])))))
        q_bins, q_weights = make(_equal_count_edges([c for c, _, _ in data], n_bins))
        q_valid = [(b, w) for b, w in zip(q_bins, q_weights) if b.n >= p["calib_min_per_bin"]]
        if len(q_valid) > len(valid):
            bins, weights, valid, scope = q_bins, q_weights, q_valid, scope + ":quantile"
    if len(valid) < p["calib_min_bins"]:
        return CalibrationTable(bins, n, False, f"有效分箱不足：只有 {len(valid)} 箱達到每箱 {p['calib_min_per_bin']} 筆（信心值太集中）。", None, scope=scope)
    n_ok = sum(1 for _, ok, _ in data if ok)
    if min(n_ok, n - n_ok) < p["calib_min_each"]:
        which = "沒被修正（看過、確認是對的）" if n_ok < n - n_ok else "被修正（改掉或標錯）"
        return CalibrationTable(bins, n, False, f"選擇偏差：{n} 筆裡「{which}」的只有 {min(n_ok, n - n_ok)} 筆，兩種各至少需要 {p['calib_min_each']} 筆。", None, scope=scope)
    total_w = sum(weights)
    ece = sum(w * abs(b.mean_confidence - b.accuracy) for b, w in zip(bins, weights) if b.n) / total_w
    ys = _pav([b.accuracy for b, _ in valid], [w for _, w in valid])
    return CalibrationTable(bins, n, True, "", float(ece), [b.mean_confidence for b, _ in valid], [float(y) for y in ys], scope)


def _label_rows(annotations: list[dict[str, Any]], stage: Optional[int], field_name: Optional[str]) -> list[dict[str, Any]]:
    return [r for r in annotations if r.get("system_confidence") is not None and not r.get("system_was_user") and (stage is None or r["stage"] == stage)
            and (field_name is None or r["field"] == field_name)]


def calibration_from_labels(annotations: list[dict[str, Any]], stage: Optional[int] = None, field_name: Optional[str] = None,
                            params: dict | None = None, mode: str = "combined") -> CalibrationTable:
    """用快速檢查的抽題資訊建校準表（見開頭「五」；權重的算法見 label_design_weights）。
      mode = "combined"（預設）：全部的標註都用，每筆依「它代表幾個元素」加權。校準表和不加權的差不多準，
        而且表上的 ECE 是「所有元素」的校準誤差（不加權的 ECE 只是「問過的題目」的，低信心的題目佔太多，會高估）。
      mode = "stratified"：只用「分層隨機抽到的」題目（保守的對照：完全不靠「最沒把握的」那些題目）。資料少時雜訊比較大。
      mode = "all"：全部的標註資料、不加權（calibration_from_annotations 的 weighting="none"）。
    輸出格式與 calibration_from_annotations 相同（scope 後面加 :weighted 或 :stratified）。"""
    rows = _label_rows(annotations, stage, field_name)
    scope = f"{stage if stage is not None else '*'}:{field_name or '*'}"
    if mode == "all":
        return build_calibration([(r["system_confidence"], not r["corrected"]) for r in rows], params, scope)
    if mode not in ("stratified", "combined"):
        raise ValueError(f"不認得的 mode：{mode}（可用 combined、stratified、all）")
    w = label_design_weights(rows, mode)
    items = [(r["system_confidence"], not r["corrected"], wi) for r, wi in zip(rows, w) if wi is not None]
    return build_weighted_calibration(items, params, scope + (":weighted" if mode == "combined" else ":stratified"))


def labeling_summary(annotations: list[dict[str, Any]], stage: Optional[int] = None, field_name: Optional[str] = None,
                     params: dict | None = None) -> dict[str, Any]:
    """快速檢查的資料夠不夠校準、各種抽題方式各幾筆：
    {"rows", "right", "wrong", "by_method": {stratified: n, uncertain: n, other: n}, "stratified_weight_sum",
     "more_total"（還差幾筆才到 calib_min_total）, "more_right", "more_wrong"（對、錯各還差幾筆）}。"""
    p = _p(params)
    rows = _label_rows(annotations, stage, field_name)
    right = sum(1 for r in rows if not r["corrected"])
    by: dict[str, int] = {}
    for r in rows:
        m = (r.get("sampling") or {}).get("method") or "other"
        by[m] = by.get(m, 0) + 1
    wsum = sum(w for w in label_design_weights(rows, "stratified") if w is not None)  # 分層抽到的題目一共代表幾個元素
    return {"rows": len(rows), "right": right, "wrong": len(rows) - right, "by_method": by, "stratified_weight_sum": round(wsum, 3),
            "more_total": max(0, int(p["calib_min_total"]) - len(rows)), "more_right": max(0, int(p["calib_min_each"]) - right),
            "more_wrong": max(0, int(p["calib_min_each"]) - (len(rows) - right))}


def label_design_weights(rows: list[dict[str, Any]], mode: str = "combined") -> list[Optional[float]]:
    """快速檢查的每一筆標註「代表幾個元素」（設計權重）。事後依實際答了幾題算，不直接用出題當下記的 inclusion_probability
    （那是出題時的值：同一層先抽到的題目記的機率比較小，直接拿來當權重，同一層裡各題的權重會不一樣，只是多了雜訊）。
    rows 是同一個階段、同一個欄位的標註資料（to_annotations 的列）；回傳和 rows 一樣長的權重，None 表示這個算法不用這一筆。

      mode = "stratified"：只用分層隨機抽到的題目。同一份工作、同一層裡每題的權重 = 層的大小 ÷ 那一層分層抽到並答了的題數
        （分層簡單隨機抽樣的標準權重）。沒有層的資訊時退回 1 ÷ inclusion_probability。
      mode = "combined"：全部的題目都用。每份工作裡，「最沒把握的」是從信心值最低的開始全部問完的，所以信心值不超過
        「最沒把握的題目裡最高的那個信心值」（門檻）的題目，每題只代表它自己（權重 1）；門檻以上的題目只有分層隨機抽到的，
        每題代表 （層的大小 − 那一層門檻以下已經問過的題數）÷ 那一層門檻以上分層抽到的題數。
        不是快速檢查來的資料（使用者自己動手改的、按「這個元素是對的」的）每筆代表它自己（權重 1）。
    已知限制：「跳過」的題目沒有人代表（視為與對錯無關的缺漏）；層的大小取那一層出題時記下的最大值。"""
    if mode not in ("stratified", "combined"):
        raise ValueError(f"不認得的 mode：{mode}（可用 stratified、combined）")

    def samp(r: dict[str, Any]) -> dict[str, Any]:
        s = r.get("sampling")
        return s if isinstance(s, dict) else {}

    def fallback(s: dict[str, Any]) -> float:
        pi = s.get("inclusion_probability")
        return 1.0 / float(pi) if isinstance(pi, (int, float)) and 0 < float(pi) <= 1 else 1.0

    tau: dict[Any, float] = {}  # 每份工作「最沒把握的」問到多高的信心值
    if mode == "combined":
        for r in rows:
            if samp(r).get("method") == "uncertain" and r.get("system_confidence") is not None:
                tau[r.get("sample")] = max(tau.get(r.get("sample"), -1.0), float(r["system_confidence"]))
    size: dict[tuple, int] = {}  # （工作、層）→ 層的大小
    n_rand: dict[tuple, int] = {}  # （工作、層）→ 分層抽到、在門檻以上的題數
    n_low: dict[tuple, int] = {}  # （工作、層）→ 門檻以下已經問過的題數（兩種抽法都算）
    for r in rows:
        s = samp(r)
        if not s.get("method") or not s.get("stratum"):
            continue
        key = (r.get("sample"), s.get("stratum"))
        if isinstance(s.get("stratum_size"), (int, float)):
            size[key] = max(size.get(key, 0), int(s["stratum_size"]))
        conf = r.get("system_confidence")
        low = mode == "combined" and conf is not None and float(conf) <= tau.get(r.get("sample"), -1.0)
        if low:
            n_low[key] = n_low.get(key, 0) + 1
        elif s.get("method") == "stratified":
            n_rand[key] = n_rand.get(key, 0) + 1
    out: list[Optional[float]] = []
    for r in rows:
        s = samp(r)
        method = s.get("method")
        if not method:
            out.append(1.0 if mode == "combined" else None)
            continue
        conf = r.get("system_confidence")
        if mode == "combined" and (method != "stratified" or (conf is not None and float(conf) <= tau.get(r.get("sample"), -1.0))):
            out.append(1.0)
            continue
        if method != "stratified":
            out.append(None)
            continue
        key = (r.get("sample"), s.get("stratum"))
        if key in size and n_rand.get(key):
            out.append(max(1.0, (size[key] - n_low.get(key, 0)) / n_rand[key]))
        else:
            out.append(fallback(s))
    return out
