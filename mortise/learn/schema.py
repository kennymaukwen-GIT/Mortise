"""學習資料夾裡每一種檔案的格式（pydantic v2；規格 2.4、2.5、3.1、3.4、3.5、3.6、6.4）。

各站之間只透過這些格式溝通。規矩：

- **帳本類的列（判斷、答案、健康計數、墓碑、群組索引、花費）一律 extra="forbid"**：多一個鍵就拒收，
  防止有人把文件上的字、檔名、原始字型名稱塞進帳本（規格 2.4「帳本裡絕對不放」）。
- 帳本列裡每一個字串欄位都有固定的格式（編號、雜湊、代碼、列舉），沒有任何「隨便寫」的文字欄位；
  tests/learn/test_schema.py 會逐欄檢查這一點，新增欄位時也要照做。
- 字型名稱只准放本機字型庫的正規化名稱（FontCandidate.name），不准放檔案裡的原始名稱（raw_name）：
  這裡擋得到的是長度、控制字元、路徑符號與 PDF 子集字型的前綴（例如 "ABCDEF+某字型"）；
  「對得到本機字型庫」由寫入的人（觀察員）負責。
- 事件列（events）與影子列（shadow）的鍵可以增加（extra="allow"），但不准出現 job、doc、filename、text 這類鍵，
  字串值最長 200 字：事件裡要指到工作，一律記 paths.salted(工作 id)（鍵名 job_hash）。
- 規格沒定格式的檔（影子列的細節、card.json、report.json、manifest.json、exam_slices.json、private_exam.json…）
  由用到的那一站定，再請地基加進這裡。

所有時間戳是 UTC、ISO 8601、尾端 Z。
"""

from __future__ import annotations

import math
import re
from typing import Annotated, Any, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, RootModel, StringConstraints, field_validator, model_validator

# ---------------------------------------------------------------- 共用的字串格式

T_ISO = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?Z$"
JOB_ID = r"^[A-Za-z0-9][A-Za-z0-9_\-]{0,63}$"  # 例如 20261207-ab12cd34ef56；合成資料自己的編號也照這個格式
HEX16 = r"^[0-9a-f]{16}$"  # doc_id 前 16 碼、加鹽雜湊（paths.salted）
SHA256 = r"^[0-9a-f]{64}$"
SLOT = r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+)+$"  # "s5.bold"、"judge.page"
GROUP = r"^[a-z][a-z_]{0,31}$"  # "screenshot"、"photo"、"scanned_pdf"、"unknown"、"all"
SCHEMA_V = r"^\d{1,4}$"
UNIT = r"^p\d{3,5}(-[a-z]+-[0-9a-f]{8}(#\d{1,4}(,\d{1,4})?)?)?$"  # 判斷單位：p001、p001-t-3fa9c2e1#0、p001-tbl-…#2,3
MODEL_ID = r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+)+@[0-9a-f]{8}$"  # "s5.bold@3f9a1c2e"
ENGINE = r"^mortise-[A-Za-z0-9.+\-]{1,240}$"
CACHE_KEY = r"^[0-9a-f]{8,64}$"
ACTION = r"^[A-Za-z0-9_.:#\-]{1,80}$"  # 修正單 id 或快速標註題目 id
CODE = r"^[a-z][a-z0-9_.:\-]{0,63}$"  # 代碼（事件種類、原因、通知代碼…）
FEATURE = r"^[a-z][a-z0-9_]{0,47}$"  # 特徵名稱
DATE = r"^\d{4}-\d{2}-\d{2}$"
PURPOSE = r"^(pipeline|learn):[a-z0-9_.\-]{1,48}$"

TIso = Annotated[str, StringConstraints(pattern=T_ISO)]
JobId = Annotated[str, StringConstraints(pattern=JOB_ID)]
Hex16 = Annotated[str, StringConstraints(pattern=HEX16)]
Sha256 = Annotated[str, StringConstraints(pattern=SHA256)]
SlotName = Annotated[str, StringConstraints(pattern=SLOT)]
GroupName = Annotated[str, StringConstraints(pattern=GROUP)]
SchemaVer = Annotated[str, StringConstraints(pattern=SCHEMA_V)]
UnitId = Annotated[str, StringConstraints(pattern=UNIT)]
ModelId = Annotated[str, StringConstraints(pattern=MODEL_ID)]
EngineVer = Annotated[str, StringConstraints(pattern=ENGINE)]
CacheKey = Annotated[str, StringConstraints(pattern=CACHE_KEY)]
ActionId = Annotated[str, StringConstraints(pattern=ACTION)]
Code = Annotated[str, StringConstraints(pattern=CODE)]
FeatureName = Annotated[str, StringConstraints(pattern=FEATURE)]
DateStr = Annotated[str, StringConstraints(pattern=DATE)]

# 候選與答案的標籤：binary 是 "false"／"true"；choose（字型）是本機字型庫的正規化名稱。
_CTRL = re.compile(r"[\x00-\x1f\x7f]")
_CTRL_OR_PATH = re.compile(r"[\x00-\x1f\x7f/\\]")
_SUBSET_PREFIX = re.compile(r"^[A-Z]{6}\+")  # PDF 子集字型的原始名稱（例如 "ABCDEF+某字型-Bold"）
_FONT_FILE = re.compile(r"\.(ttf|otf|ttc|otc|pfb|pfa|woff2?|dfont)$", re.IGNORECASE)
LABEL_MAX = 64


def check_label(v: str) -> str:
    """候選或答案的標籤：1–64 字、沒有控制字元或路徑符號、不是 PDF 子集字型的原始名稱、不是字型檔名。"""
    if not isinstance(v, str) or not 1 <= len(v) <= LABEL_MAX or v != v.strip():
        raise ValueError("標籤要是 1 到 64 字、前後沒有空白")
    if _CTRL_OR_PATH.search(v):
        raise ValueError("標籤不可以有控制字元或路徑符號")
    if _SUBSET_PREFIX.match(v):
        raise ValueError("標籤看起來是檔案裡的原始字型名稱（子集前綴），帳本只收本機字型庫的名稱")
    if _FONT_FILE.search(v):
        raise ValueError("標籤看起來是字型檔名，帳本只收本機字型庫的名稱")
    return v


Label = Annotated[str, StringConstraints(min_length=1, max_length=LABEL_MAX)]


def _finite(v: Optional[float]) -> Optional[float]:
    if v is None:
        return None
    f = float(v)
    if not math.isfinite(f):
        raise ValueError("數值必須是有限值")
    return f


FiniteFloat = Annotated[float, Field(allow_inf_nan=False)]
Prob = Annotated[float, Field(ge=0.0, le=1.0, allow_inf_nan=False)]
Count = Annotated[int, Field(ge=0)]


class _Strict(BaseModel):
    """帳本類：多一個鍵就拒收。"""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class _Loose(BaseModel):
    """讀的那一側（別人定的格式）：不認得的鍵照收。"""

    model_config = ConfigDict(extra="allow", populate_by_name=True)


# ---------------------------------------------------------------- 追蹤（mortise.trace/2；A1 的格式，讀的那一側用）


class TraceHeader(_Loose):
    format: Literal["mortise.trace/2"]
    artifact: str
    key: str
    engine: str
    models: str = ""
    ai: bool = False
    groups: dict[str, str] = Field(default_factory=dict)


class TraceRule(_Loose):
    choice: int
    conf: Optional[float] = None


class TraceModel(_Loose):
    id: str
    choice: Optional[int] = None
    conf: Optional[float] = None


class TraceDecision(_Loose):
    type: Literal["decision"]
    slot: str
    schema_: Optional[str] = Field(None, alias="schema")
    unit: str
    page: Optional[int] = None
    group: str
    rows: list[dict[str, Optional[float]]] = Field(default_factory=list)
    candidates: list[str] = Field(default_factory=list)
    rule: TraceRule
    model: Optional[TraceModel] = None
    ood: bool = False
    final: int
    by: Literal["rule", "model", "user"]
    error: Optional[str] = None
    user: Optional[str] = None


class TraceNote(_Loose):
    type: Literal["note"]
    kind: str
    unit: str
    page: Optional[int] = None
    values: dict[str, float] = Field(default_factory=dict)


# ---------------------------------------------------------------- 帳本：判斷列（decisions-YYYYMM.jsonl，v=2）


class RuleChoice(_Strict):
    choice: int = Field(ge=-1)
    conf: Optional[FiniteFloat] = None


class ModelChoice(_Strict):
    id: ModelId
    choice: Optional[int] = Field(None, ge=-1)
    conf: Optional[FiniteFloat] = None


FeatureRow = dict[FeatureName, Optional[FiniteFloat]]


def _check_feature_names(slot: str, rows: list[FeatureRow]) -> None:
    """判斷點已登記時，特徵列的鍵只能是它特徵表裡的名稱（不准夾帶別的欄）。"""
    try:
        from ..decide.slots import SLOTS
    except Exception:  # noqa: BLE001
        return
    sl = SLOTS.get(slot)
    if sl is None:
        return
    allowed = {f.name for f in sl.features} | {f"{f.name}__missing" for f in sl.features if f.indicator}
    for r in rows:
        extra = set(r) - allowed
        if extra:
            raise ValueError(f"特徵列有 {slot} 特徵表以外的欄：{sorted(extra)[:3]}")


class DecisionRow(_Strict):
    """規格 2.4 的判斷列。job 是工作 id（刪除時用它找列）；doc 是 doc_id 前 16 碼；cgroup 是加鹽的內容群組 id。"""

    v: Literal[2] = 2
    t: TIso
    job: JobId
    doc: Hex16
    cgroup: Hex16
    page: int = Field(ge=0, le=99999)
    group: GroupName
    slot: SlotName
    schema_: SchemaVer = Field(alias="schema")
    unit: UnitId
    rows: list[FeatureRow] = Field(max_length=64)
    candidates: list[Label] = Field(max_length=64)
    rule: RuleChoice
    model: Optional[ModelChoice] = None
    ood: bool = False
    final: int = Field(ge=-1)
    by: Literal["rule", "model", "user"]
    ai: bool
    engine: EngineVer
    key: CacheKey
    error: Optional[Annotated[str, StringConstraints(pattern=r"^model_error:[A-Za-z0-9_]{1,48}$")]] = None

    @field_validator("candidates")
    @classmethod
    def _labels(cls, v: list[str]) -> list[str]:
        return [check_label(x) for x in v]

    @model_validator(mode="after")
    def _consistent(self) -> "DecisionRow":
        n = len(self.candidates)
        if n and not (-1 <= self.final < n):
            raise ValueError("final 超出候選的範圍")
        if n and not (0 <= self.rule.choice < n):
            raise ValueError("規則的選擇超出候選的範圍")
        if self.model is not None and self.model.choice is not None and n and not (0 <= self.model.choice < n):
            raise ValueError("模型的選擇超出候選的範圍")
        if self.model is not None and not self.model.id.startswith(self.slot + "@"):
            raise ValueError("模型 id 與判斷點不符")
        _check_feature_names(self.slot, self.rows)
        return self


# ---------------------------------------------------------------- 帳本：答案列（answers-YYYYMM.jsonl，v=2）

GRADE_SOURCES: dict[str, tuple[str, ...]] = {
    "gold": ("user_correction", "quick_label"),
    "gold_synth": ("synthetic",),
    "silver": ("auditor:",),  # auditor:<稽核員版本>
    "bronze": ("implicit",),
}


class RandomDraw(_Strict):
    p: float = Field(gt=0.0, le=1.0, allow_inf_nan=False)  # 隨機抽題時被抽中的機率


class AnswerRow(_Strict):
    """規格 2.4 的答案列。grade 與 source 只有固定幾種組合（GRADE_SOURCES）。"""

    v: Literal[2] = 2
    t: TIso
    job: JobId
    doc: Hex16
    cgroup: Hex16
    page: int = Field(ge=0, le=99999)
    slot: SlotName
    unit: UnitId
    answer: Label
    grade: Literal["gold", "gold_synth", "silver", "bronze"]
    source: Annotated[str, StringConstraints(pattern=r"^(user_correction|quick_label|synthetic|implicit|auditor:[A-Za-z0-9_./\-]{1,32})$")]
    action: Optional[ActionId] = None
    random: Optional[RandomDraw] = None
    accepted_from: Optional[Annotated[str, StringConstraints(pattern=r"^(rule|user|" + MODEL_ID[1:-1] + r")$")]] = None
    status: Literal["ok", "pending", "void"] = "ok"
    weight: float = Field(1.0, ge=0.0, le=10.0, allow_inf_nan=False)

    @field_validator("answer")
    @classmethod
    def _label(cls, v: str) -> str:
        return check_label(v)

    @model_validator(mode="after")
    def _grade_source(self) -> "AnswerRow":
        ok = GRADE_SOURCES[self.grade]
        if not any(self.source == s or (s.endswith(":") and self.source.startswith(s)) for s in ok):
            raise ValueError(f"答案等級 {self.grade} 不可以來自 {self.source}")
        if self.random is not None and self.source != "quick_label":
            raise ValueError("只有快速標註的隨機抽題才有抽中機率")
        if self.grade in ("gold",) and self.action is None:
            raise ValueError("人工金答案一定要記是哪一個使用者動作（樣本數門檻以動作計）")
        return self


# ---------------------------------------------------------------- 帳本：事件列與影子列（鍵可以增加，但不准帶文字）

FORBIDDEN_KEYS = frozenset({"job", "job_id", "doc", "doc_id", "filename", "file", "path", "text", "comment", "content",
                            "name", "raw_name", "title", "caption", "message"})
MAX_STR = 200
# 伺服器的工作編號長這樣（jobs.py 的 create()：日期 8 碼 + "-" + secrets.token_hex(6)）。事件與影子列的自由欄位裡，
# 不論放在哪個鍵、是不是夾在一句話中間、還是拿來當鍵名，一律擋下（審查 F6：刪除工作時只改寫帶 job 欄的帳本，
# 自由欄位裡的工作編號會留下來）。doc_id 前 16 碼跟加鹽雜湊同樣是 16 碼十六進位，這裡分不出來，由 ledger.forget_job 改寫事件檔時清掉。
_JOB_ID_IN_TEXT = re.compile(r"(?<![0-9A-Za-z])\d{8}-[0-9a-f]{12}(?![0-9A-Za-z])")


def _scan_free_form(obj: Any, where: str = "") -> None:
    """事件與影子列的內容：不准出現 FORBIDDEN_KEYS 裡的鍵；字串最長 200 字；鍵與字串裡不准有工作編號。"""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if str(k).lower() in FORBIDDEN_KEYS:
                raise ValueError(f"事件不可以有 {k} 這個鍵（要指到工作請記 job_hash＝paths.salted(工作 id)）")
            if _JOB_ID_IN_TEXT.search(str(k)):
                raise ValueError(f"事件的鍵不可以是工作編號（{where}；要指到工作請記 job_hash＝paths.salted(工作 id)）")
            _scan_free_form(v, f"{where}.{k}")
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            _scan_free_form(v, where)
    elif isinstance(obj, str):
        if len(obj) > MAX_STR or _CTRL.search(obj):
            raise ValueError(f"事件的字串太長或有控制字元（{where}）")
        if _JOB_ID_IN_TEXT.search(obj):
            raise ValueError(f"事件不可以寫工作編號（{where}；要指到工作請記 job_hash＝paths.salted(工作 id)）")
    elif isinstance(obj, float) and not math.isfinite(obj):
        raise ValueError(f"事件的數值必須是有限值（{where}）")


class EventRow(_Loose):
    """{v=1, t, kind, …}：夜間報告、通知、換上與退回、關卡結果、forget、purge、observer_error…"""

    v: Literal[1] = 1
    t: TIso
    kind: Code
    job_hash: Optional[Hex16] = None

    @model_validator(mode="after")
    def _no_text(self) -> "EventRow":
        _scan_free_form(self.model_extra or {})
        _scan_free_form(getattr(self, "params", None) or {}, ".params")  # 通知的填空值（代碼格式也裝得下工作編號）
        return self


NOTICE_CODES = ("promoted", "rolled_back_auto", "suspended", "gate_failed", "insufficient", "nondeterministic",
                "unseen_input", "budget_hit", "weekly")


class NoticeEvent(EventRow):
    """通知（規格 3.4）：文字全部來自固定範本，事件裡只存代碼與要填的數字或代碼。"""

    kind: Literal["notice"] = "notice"
    code: Literal["promoted", "rolled_back_auto", "suspended", "gate_failed", "insufficient", "nondeterministic",
                  "unseen_input", "budget_hit", "weekly"]
    params: dict[Code, Union[int, float, Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.:@%\-]{0,64}$")], None]] = Field(default_factory=dict)
    read: bool = False


class NightlyStep(_Loose):
    step: int = Field(ge=0, le=8)
    slot: Optional[SlotName] = None
    group: Optional[GroupName] = None
    result: Code
    model: Optional[ModelId] = None


class NightlyEvent(EventRow):
    """夜間報告事件（規格 3.6）。"""

    kind: Literal["nightly"] = "nightly"
    run: Annotated[str, StringConstraints(pattern=r"^[0-9A-Za-z_\-]{1,40}$")]
    minutes: float = Field(ge=0.0, allow_inf_nan=False)
    finished: bool
    steps: list[NightlyStep] = Field(default_factory=list)
    cost_usd: float = Field(0.0, ge=0.0, allow_inf_nan=False)
    synth_pages_added: Count = 0
    answers_added: dict[Code, Count] = Field(default_factory=dict)


class ShadowRow(_Loose):
    """影子模式的意見（判斷層，規格 3.4）。細節由上線站定；地基只保證：有時間、有工作 id（刪除時找得到）、沒有文字。"""

    v: int = Field(1, ge=1)
    t: TIso
    job: JobId
    slot: Optional[SlotName] = None
    group: Optional[GroupName] = None
    unit: Optional[UnitId] = None
    model: Optional[ModelId] = None

    @model_validator(mode="after")
    def _no_text(self) -> "ShadowRow":
        _scan_free_form(self.model_extra or {})
        return self


# ---------------------------------------------------------------- 健康計數（health-YYYYMM.jsonl）


class HealthRow(_Strict):
    """每天每個「判斷點 × 分組 × 模型」一列合計（規格 2.4）。沒有工作 id、沒有特徵。
    units_changed、lines_changed 是地基另外加的（上線站自動退回第 2 條要「被模型改過答案」的量）：
    units_changed = 模型做主、而且選得跟規則不同的單位數；lines_changed = 這些單位落在幾個③文字行（段落數的近似值，追蹤裡沒有段落 id）。"""

    v: Literal[1] = 1
    date: DateStr
    slot: SlotName
    group: GroupName
    model: Optional[ModelId] = None
    jobs: Count = 0
    units: Count = 0
    units_by_model: Count = 0
    ood_units: Count = 0
    model_errors: Count = 0
    revert_actions: Count = 0
    units_changed: Count = 0
    lines_changed: Count = 0


# ---------------------------------------------------------------- 墓碑與群組索引


class TombstoneRow(_Strict):
    """刪除工作或撤回「拿去學」時寫下的一列；只有加鹽的雜湊（規格 2.4）。op="lift" 是補開同意時的「解除」。"""

    v: Literal[1] = 1
    t: TIso
    op: Literal["add", "lift"]
    job: Hex16
    doc: Optional[Hex16] = None
    reason: Code


U64 = Annotated[int, Field(ge=0, le=2**64 - 1)]


class GroupIndexRow(_Strict):
    """內容群組索引的一列（規格 3.2）：加鹽的工作與文件、每頁遮罩過的 dHash、加鹽的文字 MinHash。"""

    v: Literal[1] = 1
    t: TIso
    job: Hex16
    doc: Hex16
    dh: list[U64] = Field(default_factory=list, max_length=5000)
    mh: list[U64] = Field(default_factory=list, max_length=64)

    @field_validator("mh")
    @classmethod
    def _mh_len(cls, v: list[int]) -> list[int]:
        if v and len(v) != 64:
            raise ValueError("文字指紋要嘛是空的，要嘛是 64 個數")
        return v


# ---------------------------------------------------------------- 花費列（與 mortise/ai/budget.py 寫的列相同；讀的那一側用）


class CostRow(_Strict):
    v: Literal[1] = 1
    t: TIso
    id: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{1,32}$")]
    kind: Literal["reserve", "settle", "refused"]
    purpose: Annotated[str, StringConstraints(pattern=PURPOSE)]
    job: Optional[JobId] = None  # 刪除的工作改成 "deleted"
    origin: Literal["owner", "lan"] = "owner"
    model: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9.:_\-]{0,64}$")] = ""
    input: Count = 0
    output: Count = 0
    cache_write: Count = 0
    cache_read: Count = 0
    usd: float = Field(ge=0.0, allow_inf_nan=False)
    bill: Optional[Literal["usage", "reserved", "none"]] = None
    reason: Optional[Code] = None


# ---------------------------------------------------------------- 模型包（mortise.model/2；載入檢查以 mortise/decide/model.py 為準）


class Ranges(_Strict):
    lo: list[FiniteFloat]
    hi: list[FiniteFloat]
    margin: float = 0.1


class LogReg(_Strict):
    mean: list[FiniteFloat]
    scale: list[FiniteFloat]
    coef: list[FiniteFloat]
    intercept: FiniteFloat


class Tree(_Strict):
    feature: list[int]
    threshold: list[FiniteFloat]
    left: list[int]
    right: list[int]
    value: list[FiniteFloat]


class Gbdt(_Strict):
    init: FiniteFloat
    learning_rate: FiniteFloat
    trees: list[Tree] = Field(max_length=1000)


class Calibration(_Strict):
    type: Literal["platt", "none"]
    a: Optional[FiniteFloat] = None
    b: Optional[FiniteFloat] = None


class Upstream(_Strict):
    """規格 2.5 的上游指紋：任何一樣與目前不同，模型就過期（code 只供參考，不觸發過期）。"""

    stages: dict[Annotated[str, StringConstraints(pattern=r"^[1-7]$")], str]
    cfg: str
    ocr: str
    uv: str
    fonts: Optional[str] = None
    canary: Optional[str] = None
    code: Optional[str] = None


class Trained(_Loose):
    at: TIso
    backend: str
    seed: Optional[int] = None
    rows: Count = 0
    docs: Count = 0
    by_grade: dict[str, Count] = Field(default_factory=dict)
    dataset: Optional[str] = None
    code: Optional[str] = None


class ModelPack(_Strict):
    format: Literal["mortise.model/2"]
    id: ModelId
    slot: SlotName
    schema_: SchemaVer = Field(alias="schema")
    kind: Literal["binary", "choose"]
    group: GroupName
    features: list[Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,63}$")]]
    ranges: Ranges
    algo: Literal["logreg", "gbdt"]
    logreg: Optional[LogReg] = None
    gbdt: Optional[Gbdt] = None
    calibration: Optional[Calibration] = None
    tau: Prob
    upstream: Upstream
    trained: Trained
    sha256: Sha256

    @model_validator(mode="after")
    def _algo(self) -> "ModelPack":
        n = len(self.features)
        if len(self.ranges.lo) != n or len(self.ranges.hi) != n:
            raise ValueError("ranges 的長度與特徵數不同")
        if self.algo == "logreg" and self.logreg is None:
            raise ValueError("algo=logreg 時要有 logreg")
        if self.algo == "gbdt" and self.gbdt is None:
            raise ValueError("algo=gbdt 時要有 gbdt")
        return self


# ---------------------------------------------------------------- 倉庫：active.json、history.jsonl、revoked.json


class ActiveEntry(_Loose):
    model: ModelId
    sha256: Sha256
    tau: Prob
    state: Literal["watch", "live", "suspended"]
    since: Optional[TIso] = None
    previous: Optional[ModelId] = None
    path: Optional[str] = None  # 只有 --models 用的清單檔可以帶（相對於清單檔所在的資料夾）


class ActiveFile(_Strict):
    format: Literal["mortise.active/2"] = "mortise.active/2"
    updated: Optional[TIso] = None
    slots: dict[SlotName, dict[GroupName, Optional[ActiveEntry]]] = Field(default_factory=dict)
    settings: dict[str, Any] = Field(default_factory=dict)
    calibration: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _ids(self) -> "ActiveFile":
        for slot, by_group in self.slots.items():
            for e in by_group.values():
                if e is not None and not e.model.startswith(slot + "@"):
                    raise ValueError("active.json 的模型 id 與判斷點不符")
        return self


class HistoryRow(_Strict):
    t: TIso
    slot: SlotName
    group: GroupName
    action: Literal["promote", "rollback", "revoke", "suspend", "expire", "restore"]
    from_: Optional[ModelId] = Field(None, alias="from")
    to: Optional[ModelId] = None
    reason: Optional[Code] = None
    gate: Optional[Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{8,64}$")]] = None


class RevokedEntry(_Strict):
    at: TIso
    reason: Code


class RevokedFile(_Strict):
    models: dict[ModelId, RevokedEntry] = Field(default_factory=dict)


# ---------------------------------------------------------------- 關卡結果（mortise.gate/2；巢狀部分寬鬆，評測站定細節）


class GateRule(_Loose):
    id: Annotated[str, StringConstraints(pattern=r"^G\d(\.\d)?$")]
    ok: Optional[bool] = None
    value: Any = None
    need: Optional[str] = None


class GateGroup(_Loose):
    verdict: Annotated[str, StringConstraints(pattern=r"^(pass|skipped|fail:G[0-9.]+|insufficient:G[0-9.]+)$")]
    tau: Optional[Prob] = None
    rules: list[GateRule] = Field(default_factory=list)


class GateFile(_Loose):
    format: Literal["mortise.gate/2"]
    model: ModelId
    model_sha256: Sha256
    champion: str
    at: TIso
    constants: str
    machine: str
    groups: dict[GroupName, GateGroup] = Field(default_factory=dict)


# ---------------------------------------------------------------- job.json 的新欄位（伺服器那一條寫）


class JobConsent(_Strict):
    """三個分開的開關（規格 3.5）。allow_training（舊欄位）永遠等於 keep_copy。"""

    learn: bool = False
    keep_copy: bool = False
    cloud: bool = False
    at: Optional[TIso] = None
    origin: Literal["owner", "lan"] = "owner"

    @model_validator(mode="after")
    def _lan_no_cloud(self) -> "JobConsent":
        if self.origin == "lan" and self.cloud:
            raise ValueError("區網上傳的工作不可以打開「讓 Claude 看裁切小圖」")
        return self


class PinEntry(_Strict):
    model: ModelId
    sha256: Sha256
    tau: Prob


class JobPins(RootModel[dict[SlotName, dict[GroupName, PinEntry]]]):
    """job.json 的 "models"：建立工作時當下 active.json 的模型組（規格 2.5 的「釘住」）。"""

    root: dict[SlotName, dict[GroupName, PinEntry]] = Field(default_factory=dict)


# ---------------------------------------------------------------- 忙碌心跳（state/busy.json）


class BusyState(_Strict):
    """只有時間（epoch 秒）與數字，沒有工作 id。pid 是寫這個檔的伺服器程序（判斷它是不是還活著）。"""

    last_request: Optional[FiniteFloat] = None
    running: Count = 0
    last_job_end: Optional[FiniteFloat] = None
    updated: Optional[FiniteFloat] = None
    pid: Optional[int] = None


# ---------------------------------------------------------------- 帳本種類 → 格式

LEDGER_ROWS: dict[str, type[BaseModel]] = {
    "decisions": DecisionRow,
    "answers": AnswerRow,
    "shadow": ShadowRow,
    "events": EventRow,
    "health": HealthRow,
}


def validate_ledger_row(kind: str, row: dict) -> dict:
    """依帳本種類驗證一列，回傳正規化後可寫進檔案的 dict（鍵用檔案裡的名稱，例如 "schema"、"from"）。
    不合格 → ValueError（pydantic 的 ValidationError 也是 ValueError）。事件列依 kind 用更嚴的子格式（通知、夜間報告）。"""
    if kind not in LEDGER_ROWS:
        raise ValueError(f"沒有這種帳本：{kind}")
    cls = LEDGER_ROWS[kind]
    if kind == "events" and isinstance(row, dict):
        cls = {"notice": NoticeEvent, "nightly": NightlyEvent}.get(str(row.get("kind")), EventRow)
    m = cls.model_validate(row)
    return m.model_dump(mode="json", by_alias=True)
