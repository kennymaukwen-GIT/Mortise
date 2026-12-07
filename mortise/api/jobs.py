"""工作管理：每份上傳的檔案是一份工作（一個目錄），在背景執行流水線。

- 工作目錄：<根目錄>/<工作編號>/，內含原始檔、各階段產物、修正單、回饋。
- 執行：固定大小的執行緒池（PDFium 本身有全域鎖，同時跑多份不會互相破壞）。
- 進度：流水線每個階段開始、完成、沿用快取時發出事件，存在記憶體中供前端輪詢或串流。
- 保留期限：預設 30 天後自動刪除（隱私：使用者檔案不長期保存，見架構文件風險 R7）。
- 回饋資料庫：上傳時同意用於改善辨識的工作，其檔案、修正與評分另存到回饋根目錄，供評測、校準與調參使用。
- 後加的輸出格式：工作建立之後還可以再加輸出格式（add_output），只跑⑥⑦，沿用①～⑤的產物、四角與所有修正（見 JobPipeline）。

學習系統的接點（規格 2.4、2.5、3.5、5.1；mortise/learn 只在流水線外面工作，這裡只負責「發事件」與「同步刪除」）：
- 事件：on(種類, 函式) 訂閱、emit(種類, ...) 發出。emit 只把一個小字典丟進上限 200 的佇列就返回，永不阻塞轉檔；
  另一條背景執行緒把事件交給訂閱者，訂閱者出錯只記 log。發的地方：工作跑完（_run 的 finally，這份工作正在被刪除時不發）、
  修正、評分、快速檢查的回答（labeling.py）、下載（app.py）、同意開關改變。
- 同意：job.json 的 consent = {learn, keep_copy, cloud, at, origin}（三個分開的開關；舊的 allow_training 永遠等於 keep_copy）。
- 模型：建立工作時把當下換上的模型組（active.json）釘進 job.json 的 models；之後每次重跑都用釘住的那一組
  （被停用、暫停、過期的由 mortise.learn.active.models_for_job 濾掉，回到規則）。
- 花費：伺服器共用一本花費帳本（學習資料夾 costs/），上限是每份文件、轉檔每月、區網上傳每日（learn.toml）。
- 刪除工作、撤回「拿去學」：回應之前同步寫墓碑、刪帳本列（mortise.learn.ledger.forget_job），花費帳本的工作 id 改成 deleted，
  刪回饋資料庫裡的副本（forget_dataset）。其中任何一步失敗（例如磁碟滿了）：工作資料夾留著、對外仍當作已刪除，
  delete() 丟 DeleteIncomplete（API 回 503，網頁會自動再試）；之後再送一次刪除、或每隔幾小時的 purge_expired() 會重做。
"""

from __future__ import annotations

import json
import logging
import queue
import secrets
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from ..artifacts import Correction, CorrectionSource, Intent, OutputFormat
from ..config import Config
from ..learn.busy import Heartbeat
from ..pipeline import Pipeline, PipelineError
from ..pipeline.runner import STAGE_NAMES, USER_ONLY_STAGES, _digest

log = logging.getLogger(__name__)

EVENT_QUEUE_MAX = 200  # 事件佇列的上限（規格 2.4）；滿了就丟掉並計數，夜間流程會掃工作資料夾補抄
CONSENT_KEYS = ("learn", "keep_copy", "cloud")

TOTAL_STAGES = 7


@dataclass
class Progress:
    status: str = "queued"  # queued、running、done、failed
    stage: int = 0
    stage_name: str = ""
    page: Optional[int] = None
    pages: int = 0
    events: list[dict[str, Any]] = field(default_factory=list)
    error: Optional[str] = None
    started_at: Optional[float] = None
    finished_at: Optional[float] = None
    run_count: int = 0
    run_start: int = 0  # 這一次執行的第一則事件在 events 裡的位置（重跑時進度串流從這裡開始送）
    peak: float = 0.0  # 這一次執行到目前為止的最高進度（⑦提出修正時會從⑤再跑一輪，對外的進度不倒退）
    chained: bool = False  # 下一次執行是緊接著上一次的（同一份工作在跑的時候又加了格式）：進度不歸零

    def fraction(self) -> float:
        """整體進度（0 到 1），同一次執行中不會倒退：③以前逐頁計，之後逐階段計。"""
        self.peak = max(self.peak, self._estimate())
        return self.peak

    def _estimate(self) -> float:
        if self.status == "done":
            return 1.0
        if self.stage == 0:
            return 0.0
        if self.stage == 1:
            return 0.03
        if self.stage <= 4 and self.page is not None and self.pages:
            per_page = (self.page + (self.stage - 1) / 4) / self.pages
            return min(0.6, 0.05 + 0.55 * per_page)
        if self.stage < 4:  # 逐頁的階段但不知道頁數（不應發生）：照階段估，不倒退
            return 0.05 + 0.55 * (self.stage - 1) / 4
        return min(0.98, 0.6 + 0.4 * (self.stage - 4) / (TOTAL_STAGES - 4 + 1))


class _Cancelled(Exception):
    """工作在執行中被刪除：在下一個階段開始前中止流水線。"""


INTERRUPTED = "伺服器在處理這份檔案時中斷（例如重新啟動），請重新轉換。"
NOT_FINISHED = "這份工作沒有完成（處理失敗或中斷），不能再加輸出格式。請重新轉換一次。"


class DeleteIncomplete(Exception):
    """刪除沒做完：學習紀錄、花費帳本或回饋資料庫有一步清不掉（例如磁碟滿了）。
    工作資料夾留著（之後還算得出 doc_id、每一步都可以重做）、對外仍當作已刪除；再送一次刪除就從頭再做一次。
    伺服器重新啟動後工作會再出現（記在記憶體裡的「刪除中」不見了），使用者可以再刪一次。"""


class JobNotFinished(Exception):
    """工作失敗或中斷了：不能加輸出格式（API 回 409）。"""


# ---------------------------------------------------------------------- 後加的輸出格式

_ADDED = "added_outputs.json"  # 工作目錄裡：建立工作之後才加的輸出格式 {"formats": [...], "errors": {格式: 白話原因}}


def _read_added(job_dir: Path) -> dict[str, Any]:
    try:
        data = json.loads((Path(job_dir) / _ADDED).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"formats": [], "errors": {}}
    formats = [f for f in data.get("formats", []) if f in _FORMAT_VALUES]
    errors = {k: str(v) for k, v in (data.get("errors") or {}).items() if k in _FORMAT_VALUES}
    return {"formats": formats, "errors": errors}


def _write_added(job_dir: Path, data: dict[str, Any]) -> None:
    from ..pipeline.store import atomic_write_text

    atomic_write_text(Path(job_dir) / _ADDED, json.dumps(data, ensure_ascii=False, indent=1))


_FORMAT_VALUES = {f.value for f in OutputFormat}


def job_outputs(pipe: Pipeline) -> list[OutputFormat]:
    """這份工作的所有輸出格式：上傳時選的（意圖裡的）在前，之後加的依加入順序在後，不重複。"""
    intent = Intent.model_validate(pipe.state.get("intent") or {})
    out = list(dict.fromkeys(intent.outputs))
    for f in _read_added(pipe.dir)["formats"]:
        fmt = OutputFormat(f)
        if fmt not in out:
            out.append(fmt)
    return out


def format_scores(report: Any, formats: list[OutputFormat]) -> dict[str, float]:
    """各輸出格式自己的還原度（0 到 1）。

    為什麼要有：⑦的整體分數（overall_score）以最差的格式為準（見 s7_verify 開頭「整體分數」），
    加了一種較難的格式（例如 PowerPoint）之後整體分數會掉很多，但畫面上看的 PDF 其實沒變（審查實測 0.70 → 0.38）。
    網頁要顯示「畫面上那個格式」自己的分數，所以這裡把各格式的分數取出來。
    只有一種格式時，整體分數就是那個格式的分數。多種格式時，⑦目前只把各格式的分數寫在 notes 的第一行
    （「各格式的分數：可編輯 PDF 0.702；Word（版面固定） 0.808。…」，小數三位），這裡從那一行讀回來；
    讀不到的格式（⑦沒有分數）不列。⑦的報告若直接存了各格式的分數（format_scores 欄位），優先用那個。"""
    import re

    from ..stages import s7_verify

    direct = getattr(report, "format_scores", None)
    if isinstance(direct, dict) and direct:
        return {f.value: float(direct[f.value]) for f in formats if direct.get(f.value) is not None}
    if len(formats) == 1:
        return {formats[0].value: report.overall_score} if report.overall_score is not None else {}
    line = next((n for n in report.notes if n.startswith("各格式的分數：")), "")
    out: dict[str, float] = {}
    for fmt in formats:
        label = s7_verify._LABEL.get(fmt, fmt.value)
        m = re.search(r"(?:：|；)" + re.escape(label) + r" (\d+(?:\.\d+)?)", line)
        if m:
            out[fmt.value] = float(m.group(1))
    return out


# ③（辨識）同一時間只讓一份工作算。③量字型時用的字型庫（FreeType 的字型物件）整個行程共用一份，
# FreeType 不能兩條執行緒同時用同一個字型物件：兩份照片同時跑到③，整個伺服器會當掉
# （實測：預設 2 條工作執行緒、兩張照片同時上傳，約 6 秒後出現 malloc／free 記憶體錯誤或 Segmentation fault，3 次都當）。
# 只鎖③，其他階段照樣可以同時跑。fontlib 的字型物件自己加鎖之後，這把鎖就可以拿掉。
_RECOGNIZE_LOCK = threading.Lock()

# 寫 job.json 的鎖（每份工作一把，可重入）：正在跑的流水線拿著舊的 state，撤回同意的同時它寫回 job.json，
# 不能把剛撤回的同意蓋回去（見 JobPipeline._save_state、JobManager.set_consent）。
_STATE_LOCKS: dict[str, threading.RLock] = {}
_STATE_LOCKS_GUARD = threading.Lock()


def _state_lock(job_dir: Path) -> threading.RLock:
    with _STATE_LOCKS_GUARD:
        lock = _STATE_LOCKS.get(str(job_dir))
        if lock is None:
            if len(_STATE_LOCKS) > 4096:  # 很久沒用的工作：清掉（沒人拿著的鎖丟掉無妨）
                _STATE_LOCKS.clear()
            lock = _STATE_LOCKS[str(job_dir)] = threading.RLock()
        return lock


class JobPipeline(Pipeline):
    """工作用的流水線：建立工作之後才加的輸出格式也一起輸出、一起驗證。

    為什麼不把後加的格式寫進意圖：①的快取鍵含整個意圖（包括當時選的輸出格式），寫進去①就要重跑，
    ①的產物一變，②到⑤也跟著重跑（照片要重新攤平、重新辨識，四角與修正雖然保留，但白白多跑好幾十秒）。
    所以後加的格式另記在工作目錄的 added_outputs.json，①～⑤的快取鍵不變。
    這裡做兩件事：
      1. 完整重跑（例如使用者又送了修正）時：⑦開始前補跑後加格式的⑥（快取鍵與流水線本身的⑥相同的算法），
         ⑦一次驗證全部格式（快取鍵多加後加格式的產物雜湊）。
      2. run_outputs()：工作已完成時只跑⑥⑦（新格式的⑥＋全部格式的⑦），不經過 run()——run() 會把驗證迴圈從第 0 輪重來，
         上一次驗證採用過的修正單會被拿掉，⑤就得重跑。
    後加的格式輸出失敗（例如這台機器做不出這種檔）只記下原因、從清單拿掉，不讓整份工作失敗（原本的成果仍然有效）。
    ⑤的「同源同格式」判斷（target_mode）用的是上傳時選的格式；後加的格式沿用同一份⑤的成品文件。
    另外：③（辨識）真的要算的時候先拿 _RECOGNIZE_LOCK，同一時間只有一份工作在算③（原因見 _RECOGNIZE_LOCK）。"""

    _round_no = 0
    _consent_from_disk = True  # 寫回 job.json 時同意開關以檔案裡的為準（只有 set_consent 會關掉）

    def _save_state(self) -> None:
        with _state_lock(self.dir):
            if self._consent_from_disk:
                try:
                    disk = json.loads(self._state_path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    disk = None
                if isinstance(disk, dict) and isinstance(disk.get("consent"), dict):
                    self.state["consent"] = disk["consent"]
                    self.state["allow_training"] = bool(disk["consent"].get("keep_copy", disk.get("allow_training", False)))
            super()._save_state()

    def _run_once(self, round_no: int, final: bool = False):
        self._round_no = round_no
        return super()._run_once(round_no, final)

    def _cached(self, stage, name, cls, key, fn, page=None):
        if stage == 3:  # 只包住「真的要算」的那一步：③沿用快取時不必排隊
            compute = fn

            def fn():
                with _RECOGNIZE_LOCK:
                    return compute()

        if stage in (3, 4) and page is not None:
            # 使用者修正過的元素在②重跑後換了位置、編號跟著變：依原圖上的位置與字對回原來的編號再套用修正（api/labeling.py「重新對位」）
            raw = fn

            def fn():
                from .labeling import reanchor_artifact

                return reanchor_artifact(self, stage, page, raw())

        extra = self._extra_formats() if stage == 7 else []
        if not extra:
            return super()._cached(stage, name, cls, key, fn, page)
        outputs = self._export(extra)
        done = [o for o in outputs if o.format in extra]
        if not done:  # 後加的格式都輸出失敗：照原本的⑦
            return super()._cached(stage, name, cls, key, fn, page)
        key_all = _digest(key, [o.format.value for o in done], [self.store.hash_of(f"s6/{o.format.value}") for o in done])
        return super()._cached(stage, name, cls, key_all, lambda: self._verify(outputs), page)

    def _extra_formats(self) -> list[OutputFormat]:
        intent = Intent.model_validate(self.state.get("intent") or {})
        return [f for f in job_outputs(self) if f not in intent.outputs]

    def _export(self, extra: list[OutputFormat]):
        """上傳時選的格式（剛由流水線輸出好的⑥產物）＋後加格式的⑥（有快取就沿用）。"""
        from ..artifacts import OutputFile, StyledDoc
        from ..stages import s6_export

        intent = Intent.model_validate(self.state.get("intent") or {})
        outputs = [self.store.load(f"s6/{f.value}", OutputFile) for f in intent.outputs]
        styled = self.store.load("s5/styled_doc", StyledDoc)
        h5 = self.store.hash_of("s5/styled_doc")
        base = Path(self.state["filename"]).stem
        c6 = self._for_stage(6)
        for fmt in extra:
            c6f = [c for c in c6 if c.field.startswith(fmt.value + ".")]
            k6 = _digest(s6_export.VERSION, self.cfg.key("export"), h5, fmt.value, [c.model_dump(mode="json") for c in c6f])  # 與流水線的⑥同一個算法
            try:
                out, _ = super()._cached(6, f"s6/{fmt.value}", OutputFile, k6, lambda: s6_export.run(styled, fmt, base, self.cfg, self.store, c6f))
            except Exception as e:  # noqa: BLE001 —— 後加的格式做不出來：記下原因，不影響原本的成果
                _drop_added(self.dir, fmt, _export_error(fmt, e))
                continue
            outputs.append(out)
        return outputs

    def _verify(self, outputs):
        from ..artifacts import ElementList, Layout, PageSpec, SourceDoc, StyledDoc
        from ..stages import s7_verify

        doc = self.store.load("s1/source_doc", SourceDoc)
        tags = [f"page-{ref.page_index + 1:03d}" for ref in doc.pages]
        specs = [self.store.load(f"s2/{t}", PageSpec) for t in tags]
        elements = [self.store.load(f"s3/{t}", ElementList) for t in tags]
        layout = self.store.load("s4/layout", Layout)
        styled = self.store.load("s5/styled_doc", StyledDoc)
        return s7_verify.run(doc, specs, elements, layout, styled, outputs, self.cfg, self.store, self._round_no)

    # ---------- 只跑⑥⑦ ----------
    def outputs_ready(self) -> bool:
        """上一次執行已完成、①～⑦的產物都在：可以只跑⑥⑦。"""
        if self.state.get("status") != "done" or not self.store.has("s1/source_doc") or not self.store.has("s5/styled_doc"):
            return False
        intent = Intent.model_validate(self.state.get("intent") or {})
        return all(self.store.has(f"s6/{f.value}") for f in intent.outputs) and self.store.has("s7/fidelity_report") and self.store.has("s4/layout")

    def run_outputs(self):
        """只跑⑥⑦：用目前的①～⑤產物輸出後加的格式，再驗證全部格式（驗證迴圈不重來，沿用上一次的輪次）。
        ⑦的快取鍵與流水線本身的⑦同一個算法（上游產物雜湊＋輪次），沒有新格式要做時直接沿用。"""
        from ..artifacts import FidelityReport, OutputFile, SourceDoc
        from ..stages import s7_verify

        rounds = self.state.get("rounds") or []
        self._round_no = int(rounds[-1].get("round", 0)) if rounds else 0
        intent = Intent.model_validate(self.state.get("intent") or {})
        doc = self.store.load("s1/source_doc", SourceDoc)
        tags = [f"page-{ref.page_index + 1:03d}" for ref in doc.pages]
        k7 = _digest(s7_verify.VERSION, self.cfg.key("verify", "recognize"), [self.store.hash_of(f"s2/{t}") for t in tags],
                     [self.store.hash_of(f"s3/{t}") for t in tags], self.store.hash_of("s4/layout"), self.store.hash_of("s5/styled_doc"),
                     [self.store.hash_of(f"s6/{f.value}") for f in intent.outputs], self._round_no)
        originals = [self.store.load(f"s6/{f.value}", OutputFile) for f in intent.outputs]
        report, _ = self._cached(7, "s7/fidelity_report", FidelityReport, k7, lambda: self._verify(originals))
        self._note_round(report)
        return report

    def _note_round(self, report) -> None:
        """⑦重新驗證過全部格式：在工作狀態的 rounds 後面記一筆（同一個輪次、這一次的分數、驗證了哪些格式、added_output），
        讓 rounds 的最後一筆與報告的 overall_score 一致（之前的紀錄保留，看得出分數是加了哪個格式才變的）。
        重新讀一次 job.json 再寫：正在處理時送來的修正單由另一個 Pipeline 寫進去，直接用這裡手上（舊的）state 存檔會把它蓋掉。"""
        try:
            fresh = json.loads(self._state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        rounds = fresh.get("rounds") or []
        if not rounds:
            return
        formats = [f.value for f in job_outputs(self)]
        last = rounds[-1]
        if last.get("score") == report.overall_score and last.get("outputs", formats) == formats:
            return  # 沒有變（例如後加的格式輸出失敗，⑦沿用原本的結果）
        rounds.append({"round": last.get("round", 0), "score": report.overall_score, "proposed": len(report.corrections_proposed),
                       "outputs": formats, "added_output": True})
        fresh["rounds"] = rounds
        self.state["rounds"] = rounds
        from ..pipeline.store import atomic_write_text

        atomic_write_text(self._state_path, json.dumps(fresh, ensure_ascii=False, indent=1))


def _export_error(fmt: OutputFormat, e: Exception) -> str:
    from ..stages import s6_export

    if isinstance(e, s6_export.ExportNotImplemented):
        return str(e)
    return f"輸出 {fmt.value} 時發生錯誤：{e}"


def _drop_added(job_dir: Path, fmt: OutputFormat, reason: str) -> None:
    data = _read_added(job_dir)
    data["formats"] = [f for f in data["formats"] if f != fmt.value]
    data["errors"][fmt.value] = reason
    _write_added(job_dir, data)


class JobManager:
    def __init__(self, root: Path, workers: int = 2, retention_days: float = 30.0, cfg: Optional[Config] = None, feedback_root: Optional[Path] = None,
                 *, learn_root: Optional[Path] = None):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.feedback_root = Path(feedback_root) if feedback_root else None
        # 學習資料夾：None 表示每次用到時取 mortise.learn.paths.root()（環境變數 MORTISE_LEARN；測試每一個都換）
        self.learn_root = Path(learn_root) if learn_root else None
        self.retention_s = retention_days * 86400
        self.cfg = cfg
        self.pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="mortise-job")
        self.progress: dict[str, Progress] = {}
        self.lock = threading.Lock()
        self.running: set[str] = set()
        # 正在跑的工作又要求再跑一次（加格式、送修正）：記下來，這一次跑完立刻接著跑（值：是否只跑⑥⑦；只要有一次要整份重跑就整份）
        self.waiting: dict[str, bool] = {}
        self.deleting: set[str] = set()  # 已要求刪除、但流水線還在跑的工作：對外當作已經不存在，停下來後立刻刪掉檔案
        # 已要求刪除、而且學習紀錄等都清乾淨了的工作：只有這些才可以刪工作資料夾（清不掉的留著資料夾，等重試）
        self.forgotten: set[str] = set()
        self._dataset_locks: dict[str, threading.Lock] = {}  # 每份工作一把：讀改寫回饋資料庫的 .feedback.json（update_dataset）
        # 伺服器忙不忙（state/busy.json）：夜間流程靠它判斷「閒置 30 分鐘、沒有轉檔在跑」
        self.busy = Heartbeat(self.learn_root)
        # 事件（見檔頭）：訂閱者、佇列、派送的執行緒（第一次 on() 時才啟動）
        self.events_missed = 0
        self._listeners: list[tuple[str, Callable[[dict[str, Any]], None]]] = []
        self._events: "queue.Queue[dict[str, Any]]" = queue.Queue(maxsize=EVENT_QUEUE_MAX)
        self._event_thread: Optional[threading.Thread] = None
        self._ledgers: dict[tuple, Any] = {}  # 花費帳本（以學習資料夾與上限為鍵）
        self._settings_cache: dict[str, tuple[tuple, Any]] = {}
        self._groups_cache: dict[tuple[str, str], list[str]] = {}  # （工作, ①產物雜湊）→ 這份文件各頁的輸入分組
        self._model_errors_seen: set[tuple] = set()  # 已經記過的模型問題（判斷點, 分組, 代碼）與（工作, 判斷點, 分組, 代碼）

    # ---------- 事件 ----------
    def on(self, kind: str, fn: Callable[[dict[str, Any]], None]) -> None:
        """訂閱事件（kind="*" 收全部）。第一次訂閱時啟動派送事件的背景執行緒。"""
        with self.lock:
            self._listeners.append((kind, fn))
            if self._event_thread is None:
                self._event_thread = threading.Thread(target=self._dispatch_events, name="mortise-events", daemon=True)
                self._event_thread.start()

    def off(self, kind: str, fn: Callable[[dict[str, Any]], None]) -> None:
        """取消訂閱（觀察員卸下時用）。沒訂閱過就什麼都不做。"""
        with self.lock:
            self._listeners = [(k, f) for k, f in self._listeners if not (k == kind and f is fn)]

    def emit(self, kind: str, **payload: Any) -> None:
        """發一個事件。永不阻塞：沒有任何訂閱者 → 什麼都不做；佇列滿了 → events_missed 加一、丟掉。
        事件字典 = {"kind": 種類, "t": UTC 時間, **payload}。"""
        if not self._listeners:
            return
        event = {"kind": kind, "t": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), **payload}
        try:
            self._events.put_nowait(event)
        except queue.Full:
            with self.lock:
                self.events_missed += 1

    def _dispatch_events(self) -> None:
        while True:
            event = self._events.get()
            for kind, fn in list(self._listeners):
                if kind != "*" and kind != event.get("kind"):
                    continue
                try:
                    fn(dict(event))
                except Exception as e:  # noqa: BLE001 —— 訂閱者出錯不影響轉檔，也不影響別的訂閱者
                    log.warning("事件 %s 的訂閱者出錯（%s），已略過。", event.get("kind"), type(e).__name__)

    # ---------- 學習系統：設定、模型、花費 ----------
    def _learn_settings(self):
        """learn.toml（不存在就是內建預設；依檔案的修改時間快取）。讀不到一律用預設，不讓轉檔失敗。"""
        from ..learn import paths, settings

        try:
            f = paths.settings_file(self.learn_root)
            try:
                st = f.stat()
                stamp: tuple = (st.st_ino, st.st_mtime_ns, st.st_size)
            except FileNotFoundError:
                stamp = ()
            hit = self._settings_cache.get(str(f))
            if hit is not None and hit[0] == stamp:
                return hit[1]
            s = settings.load(self.learn_root)
            self._settings_cache[str(f)] = (stamp, s)
            return s
        except Exception:  # noqa: BLE001
            return settings.defaults()

    def consent_defaults(self, origin: str) -> dict[str, bool]:
        """上傳時沒送的開關用的預設：擁有者 → learn.toml 的 consent.owner_*（預設：拿去學開、其他關）；區網 → 全關。"""
        if origin != "owner":
            return {"learn": False, "keep_copy": False, "cloud": False}
        c = self._learn_settings().consent
        return {"learn": bool(c.owner_learn), "keep_copy": bool(c.owner_keep_copy), "cloud": bool(c.owner_cloud)}

    def _base_cfg(self) -> Config:
        return self.cfg or Config.load()

    def _job_state(self, job_id: str) -> dict[str, Any]:
        try:
            data = json.loads((self.root / job_id / "job.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _model_error(self, job_id: str):
        def report(slot: str, group: str, code: str) -> None:
            # 狀態每秒被輪詢好幾次、每次都重算模型組：log 每個問題只記一次，事件每份工作每個問題只發一次
            key, per_job = (slot, group, code), (job_id, slot, group, code)
            with self.lock:
                first_log = key not in self._model_errors_seen
                first_job = per_job not in self._model_errors_seen
                if len(self._model_errors_seen) > 10000:
                    self._model_errors_seen.clear()
                self._model_errors_seen.update((key, per_job))
            if first_log:
                log.warning("學出來的模型 %s／%s 不能用（%s），這一格改用規則。", slot, group, code)
            if first_job:
                self.emit("model_error", job=job_id, slot=slot, group=group, code=code)

        return report

    def models_for(self, job_id: str, state: Optional[dict[str, Any]] = None):
        """這份工作這次該用的模型組：job.json 釘住的那一組，濾掉停用、暫停、過期、壞掉的。算不出來 → 空的模型組（只用規則）。"""
        from ..decide.model import EMPTY_MODELS

        pins = (state if state is not None else self._job_state(job_id)).get("models")
        if not pins:
            return EMPTY_MODELS
        try:
            from ..learn import active

            return active.models_for_job(pins, root=self.learn_root, cfg=self._base_cfg(), on_error=self._model_error(job_id))
        except Exception as e:  # noqa: BLE001 —— 學習資料夾出問題不該讓轉檔失敗：回到規則
            log.warning("讀不到這份工作釘住的模型（%s），這次只用規則。", type(e).__name__)
            return EMPTY_MODELS

    def config_for(self, job_id: str) -> Config:
        """這份工作用的設定：伺服器的設定加上這份工作釘住的模型組。"""
        return self._base_cfg().with_models(self.models_for(job_id))

    def cost_ledger(self):
        """伺服器共用一本花費帳本（學習資料夾 costs/costs-YYYYMM.jsonl）：上限是每份文件（default.toml 的
        [ai].max_cost_per_document_usd）、轉檔每月（learn.toml 的 budget.pipeline_monthly_usd）、區網上傳每日（budget.lan_daily_usd）。"""
        from ..ai.budget import CostLedger, Limits
        from ..learn import paths

        b = self._learn_settings().budget
        per_doc = self._base_cfg().section("ai").get("max_cost_per_document_usd")
        limits = Limits(per_document_usd=float(per_doc) if per_doc is not None else None, monthly_usd=float(b.pipeline_monthly_usd),
                        lan_daily_usd=float(b.lan_daily_usd), scope="pipeline:")
        folder = paths.costs_dir(self.learn_root)
        key = (str(folder.absolute()), limits)
        with self.lock:
            ledger = self._ledgers.get(key)
            if ledger is None:
                ledger = CostLedger(folder, paths.lock_file("costs", self.learn_root), limits, monthly=True)
                self._ledgers = {k: v for k, v in self._ledgers.items() if k[0] != key[0]}  # 上限改了：同一個資料夾只留新的
                self._ledgers[key] = ledger
        return ledger

    def _origin(self, state: dict[str, Any]) -> str:
        """流水線用的來源（區網工作套每日上限）。與 consent_of() 同一條規則：學習系統之前建立、沒有 consent 的舊工作
        來源不明，一律當區網（整合時統一；原本這裡當擁有者、狀態卻回區網，兩邊不一致）。"""
        return self.consent_of(state)["origin"]

    def _job_pipeline(self, job_id: str, on_event=None) -> "JobPipeline":
        state = self._job_state(job_id)
        try:
            cfg = self._base_cfg().with_models(self.models_for(job_id, state))
        except Exception:  # noqa: BLE001
            cfg = self._base_cfg()
        try:
            costs = self.cost_ledger()
        except Exception as e:  # noqa: BLE001 —— 花費帳本建不起來：用這份工作自己的帳本（只有每份文件的上限）
            log.warning("伺服器的花費帳本建不起來（%s），這份工作改用自己的帳本。", type(e).__name__)
            costs = None
        return JobPipeline(self.root / job_id, cfg=cfg, on_event=on_event, costs=costs, origin=self._origin(state))

    # ---------- 建立與查詢 ----------
    def create(self, upload: Path, filename: str, intent: Intent, allow_training: bool = False, *,
               consent: Optional[dict[str, Any]] = None, origin: str = "owner") -> str:
        """建立工作。consent 為 None：{"learn": False, "keep_copy": allow_training, "cloud": False}；
        給了就用給的（沒給的鍵用同樣的預設）。區網上傳（origin="lan"）的 cloud 一律關。
        job.json 記 consent（含時間與來源）、allow_training（= keep_copy，舊程式照讀）、models（當下換上的模型組）。"""
        origin = "lan" if origin == "lan" else "owner"
        given = consent or {}
        c = {"learn": bool(given.get("learn", False)), "keep_copy": bool(given.get("keep_copy", allow_training)),
             "cloud": bool(given.get("cloud", False))}
        if origin == "lan":
            c["cloud"] = False
        c["at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        c["origin"] = origin
        try:
            from ..learn import active

            pins = active.current_pins(self.learn_root)
        except Exception as e:  # noqa: BLE001 —— 讀不到 active.json：這份工作不用任何學出來的模型
            log.warning("讀不到目前換上的模型（%s），這份工作只用規則。", type(e).__name__)
            pins = {}
        job_id = time.strftime("%Y%m%d") + "-" + secrets.token_hex(6)
        pipe = Pipeline(self.root / job_id, cfg=self.cfg)
        pipe.start(upload, filename, intent)
        pipe.state.update({"created_at": time.time(), "allow_training": c["keep_copy"], "consent": c, "models": pins})
        pipe._save_state()
        self.submit(job_id)
        return job_id

    def exists(self, job_id: str) -> bool:
        return _safe_id(job_id) and job_id not in self.deleting and (self.root / job_id / "job.json").exists()

    def pipeline(self, job_id: str) -> Pipeline:
        """這份工作的流水線：用釘住的模型組、伺服器共用的花費帳本、這份工作的來源（區網工作套每日上限）。"""
        if not self.exists(job_id):
            raise KeyError(job_id)
        return self._job_pipeline(job_id)

    def consent_of(self, state: dict[str, Any]) -> dict[str, Any]:
        """job.json 的 consent；學習系統之前建立的工作沒有這一欄：照舊的 allow_training 補上，來源不明一律當區網（不能補開）。"""
        c = state.get("consent")
        if isinstance(c, dict):
            out = {k: bool(c.get(k, False)) for k in CONSENT_KEYS}
            out.update(at=c.get("at"), origin="lan" if c.get("origin") == "lan" else "owner")
            return out
        return {"learn": False, "keep_copy": bool(state.get("allow_training", False)), "cloud": False, "at": None, "origin": "lan"}

    def _page_groups(self, pipe: Pipeline) -> list[str]:
        """這份文件各頁的輸入分組（①做完才知道；還沒做完 → []）。以①產物的雜湊快取。"""
        try:
            if not pipe.store.has("s1/source_doc"):
                return []
            h = pipe.store.hash_of("s1/source_doc")
            key = (pipe.dir.name, h)
            hit = self._groups_cache.get(key)
            if hit is None:
                from ..artifacts import SourceDoc
                from ..decide.slots import group_of

                doc = pipe.store.load("s1/source_doc", SourceDoc)
                hit = sorted({group_of(ref.input_type.value) for ref in doc.pages})
                if len(self._groups_cache) > 256:
                    self._groups_cache.clear()
                self._groups_cache[key] = hit
            return hit
        except Exception:  # noqa: BLE001
            return []

    def learned_models(self, job_id: str, pipe: Optional[Pipeline] = None) -> list[dict[str, str]]:
        """這份工作用到的學出來的模型：釘住的、濾過停用暫停過期之後、而且分組出現在這份文件裡的（照片工作不顯示截圖的模型）。"""
        pipe = pipe or self.pipeline(job_id)
        if not pipe.state.get("models"):
            return []
        ms = getattr(pipe.cfg, "models", None)
        if not ms:
            return []
        groups = set(self._page_groups(pipe))
        return [{"slot": m.slot, "group": m.group, "model": m.id} for m in sorted(ms.models, key=lambda m: (m.slot, m.group)) if m.group in groups]

    def status(self, job_id: str) -> dict[str, Any]:
        pipe = self.pipeline(job_id)
        prog = self.progress.get(job_id)
        state = pipe.state
        status = prog.status if prog else {"done": "done", "failed": "failed", "running": "failed", "ready": "queued"}.get(state.get("status", ""), state.get("status", ""))
        interrupted = prog is None and state.get("status") == "running"  # 伺服器重新啟動前還在處理：記錄停在 running
        consent = self.consent_of(state)
        return {
            "job_id": job_id,
            "filename": state.get("filename"),
            "status": status,
            "progress": round(prog.fraction(), 3) if prog else (1.0 if status == "done" else 0.0),
            "stage": prog.stage if prog else None,
            "stage_name": prog.stage_name if prog else None,
            "page": (prog.page + 1) if prog and prog.page is not None else None,
            "pages": prog.pages if prog else None,
            "error": (prog.error if prog else None) or state.get("error") or (INTERRUPTED if interrupted else None),
            "rounds": state.get("rounds", []),
            "corrections": len(state.get("corrections", [])),
            "intent": state.get("intent"),
            "created_at": state.get("created_at"),
            "allow_training": state.get("allow_training", False),
            # 所有輸出格式（上傳時選的＋之後加的）；後加的格式輸出失敗時，原因在 output_errors（格式 → 白話原因）
            "outputs": [f.value for f in job_outputs(pipe)],
            "output_errors": _read_added(pipe.dir)["errors"],
            # 三個同意開關（拿去學、保留原檔副本、讓 Claude 看裁切小圖）與來源（這台電腦的擁有者／區網）
            "consent": consent,
            "origin": consent["origin"],
            # 這份工作用到的學出來的模型（網頁的「改回規則」只在有的時候出現）
            "learned_models": self.learned_models(job_id, pipe),
        }

    def events_since(self, job_id: str, index: int) -> list[dict[str, Any]]:
        prog = self.progress.get(job_id)
        return prog.events[index:] if prog else []

    def run_start(self, job_id: str) -> int:
        """最近一次排入執行的第一則事件的位置（進度串流從這裡開始送）。"""
        prog = self.progress.get(job_id)
        return prog.run_start if prog else 0

    # ---------- 執行 ----------
    def submit(self, job_id: str, outputs_only: bool = False) -> None:
        with self.lock:
            prog = self.progress.setdefault(job_id, Progress())
            if job_id in self.running:
                # 正在跑：不動對外的狀態與進度（仍是「處理中」，不歸零），這一次跑完接著再跑（見 _run 的 finally）。
                self.waiting[job_id] = outputs_only and self.waiting.get(job_id, True)
                if not outputs_only:  # 送了修正、要整份重跑：之後連上的進度串流從這裡開始，不先收到前面的事件
                    prog.run_start = len(prog.events)
                return
            prog.status = "queued"
            prog.error = None
            prog.stage, prog.page, prog.peak = 0, None, 0.0
            prog.run_start = len(prog.events)
        self.pool.submit(self._run, job_id, outputs_only)

    def add_output(self, job_id: str, fmt: OutputFormat) -> bool:
        """給工作加一種輸出格式：只跑⑥⑦，沿用①～⑤的產物（四角與所有修正都保留）。
        工作還在跑時，排在這一次執行之後。這個格式已經有了（上傳時選的、或之前加過的）就不做任何事，回傳 False。
        工作失敗或中斷了：丟出 JobNotFinished（不改格式清單、不重跑）。"""
        pipe = self.pipeline(job_id)
        with self.lock:
            if fmt in job_outputs(pipe):
                return False
            prog = self.progress.get(job_id)
            word = prog.status if prog else pipe.state.get("status")
            if word not in ("done", "queued", "running") or (prog is None and word != "done"):
                raise JobNotFinished(NOT_FINISHED)  # 伺服器重新啟動前沒跑完的工作，job.json 停在 running：也算中斷
            data = _read_added(pipe.dir)
            data["formats"].append(fmt.value)
            data["errors"].pop(fmt.value, None)  # 之前加過但失敗：重新試
            _write_added(pipe.dir, data)
        self.submit(job_id, outputs_only=True)
        return True

    def add_corrections(self, job_id: str, corrections: list[Correction]) -> None:
        # ②到⑤的修正單一律以「使用者的修正」套用（信心 1.0、上鎖），所以來源必須是使用者（規格 5.1 第 1 項）。
        # 在記下任何東西之前先檢查：有一張不是，就一張都不收、丟 ValueError。
        bad = [c for c in corrections if c.target_stage in USER_ONLY_STAGES and c.source != CorrectionSource.USER]
        if bad:
            raise ValueError(f"②到⑤的修正單只接受使用者送出的（收到來源「{getattr(bad[0].source, 'value', bad[0].source)}」），這批修正單都沒有加入。")
        pipe = self.pipeline(job_id)
        self.record_corrections(job_id, corrections)  # 先記下系統當時的值，再重跑
        if job_id not in self.running:  # 修正指到的元素記下原圖上的位置（②重跑後還找得到；處理中時產物可能新舊混在一起，不記）
            from .labeling import capture_anchors

            capture_anchors(pipe, corrections)
        pipe.add_corrections(corrections)
        self.submit(job_id)

    def _run(self, job_id: str, outputs_only: bool = False) -> None:
        with self.lock:
            if job_id in self.running:  # 同一份工作不同時跑兩次：這一次跑完再接著跑（見 finally）
                self.waiting[job_id] = outputs_only and self.waiting.get(job_id, True)
                return
            if job_id in self.deleting or not (self.root / job_id / "job.json").exists():  # 排隊時就被刪除了
                self.progress.pop(job_id, None)
                return
            self.running.add(job_id)
            prog = self.progress.setdefault(job_id, Progress())
            chained, prog.chained = prog.chained, False
        prog.status, prog.started_at, prog.stage, prog.page = "running", time.time(), 0, None
        if not (chained and outputs_only):  # 緊接著上一次、只跑⑥⑦：進度接著上一次，不歸零
            prog.peak = 0.0
        prog.run_count += 1
        self.busy.job_started(job_id)  # 忙碌心跳：有轉檔在跑，夜間流程不開始
        holder: dict[str, Pipeline] = {}

        def count_pages() -> None:
            """頁數（逐頁的進度要用）：①完成後才知道；重跑時①的產物已經在了。"""
            try:
                from ..artifacts import SourceDoc

                pipe = holder.get("pipe")
                if pipe is not None and pipe.store.has("s1/source_doc"):
                    prog.pages = len(pipe.store.load("s1/source_doc", SourceDoc).pages)
            except Exception:
                pass

        def on_event(e: dict[str, Any]) -> None:
            if job_id in self.deleting:
                raise _Cancelled()
            prog.stage = e["stage"]
            prog.stage_name = e["stage_name"]
            prog.page = e.get("page")
            if e["stage"] == 1 and e.get("status") in ("done", "cached") and not prog.pages:
                count_pages()
            prog.events.append({**e, "t": round(time.time(), 3), "progress": round(prog.fraction(), 3)})

        result, error = "done", None
        try:
            pipe = self._job_pipeline(job_id, on_event=on_event)  # 釘住的模型組、伺服器的花費帳本
            holder["pipe"] = pipe
            count_pages()
            if outputs_only and pipe.outputs_ready():
                pipe.run_outputs()  # 加輸出格式：只跑⑥⑦
            elif outputs_only and pipe.state.get("status") == "failed":
                # 加格式時這份工作已經失敗了（例如加格式時正在跑的那一次失敗）：不整份重跑，後加的格式拿掉並記下原因
                for fmt in pipe._extra_formats():
                    _drop_added(pipe.dir, fmt, NOT_FINISHED)
                raise PipelineError(pipe.state.get("error") or NOT_FINISHED)
            else:
                pipe.run()  # 工作還沒跑完過（例如中斷後產物不齊）：整份跑，①～⑤有快取的照樣沿用
        except PipelineError as e:
            result, error = "failed", str(e)
        except _Cancelled:
            result, error = "failed", "這份工作已被刪除。"
        except Exception as e:  # 未預期的錯誤：記下來，不讓執行緒池掛掉
            result, error = "failed", f"處理時發生未預期的錯誤：{e}"
        finally:
            with self.lock:
                self.running.discard(job_id)
                deleting = job_id in self.deleting
                # 學習紀錄還沒清乾淨（delete() 還在清、或清失敗等重試）就不刪資料夾：交給 delete() 刪（見 delete）
                remove = deleting and job_id in self.forgotten
                again = None if deleting else self.waiting.pop(job_id, None)
                if deleting:
                    self.waiting.pop(job_id, None)
                prog.finished_at = time.time()
                if again is None:
                    prog.status, prog.error = result, error
                else:
                    # 跑的時候又加了格式或送了修正：不對外宣告完成（網頁會以為新格式沒做出來），排隊接著跑；結果以最後一次為準
                    prog.status, prog.chained = "queued", True
            if again is None:
                prog.events.append({"status": prog.status, "t": round(time.time(), 3), "progress": round(prog.fraction(), 3), "error": prog.error})
            else:
                self.pool.submit(self._run, job_id, again)
            self.busy.job_finished(job_id)
            if remove:
                self._remove(job_id)
            elif deleting:
                pass  # 被要求刪除的工作：不發「跑完」事件；資料夾等 delete() 清完學習紀錄再刪
            elif again is None:
                # 「跑完」事件（觀察員之後把追蹤抄進帳本）。這份工作正在被刪除時不發：刪除已經寫好墓碑、刪了帳本列，
                # 不能讓一個晚到的「跑完」事件把它抄回去（規格 2.4、5.1 第 15 項）。緊接著還要再跑一次時，等最後一次跑完才發。
                st = holder.get("pipe").state.get("status") if holder.get("pipe") is not None else None
                self.emit("job_done", job=job_id, status=st or result, outputs_only=bool(outputs_only))

    # ---------- 回饋 ----------
    def save_feedback(self, job_id: str, feedback: dict[str, Any]) -> Path:
        """存一份回饋（評分、意見、某個元素對或錯、回報錯誤的標籤）。
        一律存在工作目錄（隨工作在保留期限後刪除）；使用者同意用於改善辨識時，另外收進回饋資料庫（見 _to_dataset）。
        收進回饋庫的格式和匯出的回饋包相同（eval.feedback.feedback_from_job）：評分 → page_ratings（同一頁以最新一次為準）；
        「這個元素是對的」→ confirmations；「這個元素有錯」與標籤 → issues。元素的回饋會記下那個元素當時的值與信心值（校準要用）。"""
        pipe = self.pipeline(job_id)
        folder = pipe.dir / "feedback"
        folder.mkdir(exist_ok=True)
        path = folder / f"{time.strftime('%Y%m%dT%H%M%S')}-{secrets.token_hex(3)}.json"
        record = {"job_id": job_id, "filename": pipe.state.get("filename"), "allow_training": pipe.state.get("allow_training", False), "received_at": time.time(), **feedback}
        path.write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
        if pipe.state.get("allow_training") and self.feedback_root is not None:
            self._to_dataset(job_id, _feedback_entry(pipe, feedback))
        self.emit("feedback", job=job_id)  # 事件只帶工作編號：觀察員自己去讀（不帶評語文字）
        return path

    def record_corrections(self, job_id: str, corrections: list[Correction]) -> None:
        """使用者的修正也是回饋：連同系統當時的值與信心值一起收進回饋資料庫（需同意）。
        不論是否同意，每筆修正連同系統當時的值也追加到工作目錄的 feedback/corrections.jsonl（隨工作過期刪除），
        這樣沒同意的工作匯出回饋包時，修正單也有系統當時的值。
        四角（corners）的 system_value 是系統「自動偵測」的快照（四角、status、信心值、各角誤差、使用者拉動的位移，見 corners_snapshot）；
        第二次以後拉四角時，系統當時的值已經是使用者上一次拉的四角，仍以第一次自動偵測的快照為準（另記上一次使用者的四角）。
        格式不對的四角修正單（②會略過的：不是四個有限的點、自我交叉、太小）不收進回饋庫。"""
        pipe = self.pipeline(job_id)
        items = []
        try:
            from ..eval.feedback import resolve_value
            from ..eval.runner import load_artifacts

            arts = load_artifacts(pipe)
        except Exception:
            arts, resolve_value = None, None
        for c in corrections:
            item = c.model_dump(mode="json")
            if c.field == "corners":
                if not _corners_usable(pipe, c):
                    continue  # ②會略過這張修正單：不當成使用者的答案
                snap = corners_snapshot(pipe, c)
                if snap is not None:
                    item["system_value"], item["system_confidence"] = snap, snap.get("confidence")
                items.append(item)
                continue
            if arts is not None:
                try:
                    snap = resolve_value(arts, c.target_stage, c.field, c.element_id, c.page_index)
                    if snap.get("resolved"):
                        item["system_value"] = snap.get("system_value")
                        item["system_confidence"] = snap.get("system_confidence")
                except Exception:
                    pass
            items.append(item)
        _append_snapshots(pipe, items)
        self._to_dataset(job_id, {"corrections": items})
        self.emit("corrections", job=job_id, ids=[c.id for c in corrections])

    def _to_dataset(self, job_id: str, entry: dict[str, Any]) -> Optional[Path]:
        """回饋資料庫：<回饋根目錄>/samples/ 下放樣本檔與同名的 .feedback.json（mortise.feedback/1 格式），
        可以直接拿來跑 python -m mortise.eval run、annotations、calibrate、tune。只收使用者同意的工作。"""
        def merge(data: dict[str, Any]) -> dict[str, Any]:
            for key in ("comments", "page_ratings", "corrections", "confirmations", "issues"):
                data.setdefault(key, [])
                if key == "page_ratings" and entry.get(key):  # 同一頁重新評分：以最新一次為準
                    pages = {r.get("page_index") for r in entry[key]}
                    data[key] = [r for r in data[key] if r.get("page_index") not in pages]
                items = entry.get(key, [])
                if key == "corrections":  # 同一份工作的同一張修正單只收一次（重新打開保留副本時會整批再送一次）
                    seen = {c.get("id") for c in data[key] if isinstance(c, dict) and c.get("id")}
                    items = [c for c in items if not (isinstance(c, dict) and c.get("id") and c.get("id") in seen)]
                data[key] += items
            if not data["issues"]:
                data.pop("issues")
            return data

        return self.update_dataset(job_id, merge)

    def update_dataset(self, job_id: str, fn: Any) -> Optional[Path]:
        """同意的工作：在這份工作的鎖裡讀、改、寫回饋資料庫的 .feedback.json（fn 拿到目前的內容，回傳要寫回的內容）。
        _to_dataset（評分、修正）與快速檢查的同步（api/labeling.py 的 _sync_dataset）都走這裡：兩邊同時寫不會蓋掉對方
        （審查 2026-12-06：沒有共用鎖時，11 張修正單有 1 張沒進回饋庫）。沒同意或沒有回饋資料庫時回 None。"""
        pipe = self.pipeline(job_id)
        if not pipe.state.get("allow_training") or self.feedback_root is None:
            return None
        with self.lock:
            lock = self._dataset_locks.setdefault(job_id, threading.Lock())
        with lock:
            if job_id in self.deleting or not self._job_state(job_id).get("allow_training"):
                return None  # 等鎖的時候工作被刪除、或撤回了「保留原檔副本」：不寫（不然剛刪掉的副本又被寫回來）
            samples = self.feedback_root / "samples"
            samples.mkdir(parents=True, exist_ok=True)
            name = f"{job_id}__{pipe.state.get('filename', 'upload')}"
            sample = samples / name
            if not sample.exists():
                shutil.copyfile(pipe.dir / pipe.state["source"], sample)
            fb_path = samples / (Path(name).stem + ".feedback.json")
            data: dict[str, Any] = {"schema": "mortise.feedback/1", "sample": name, "author": "user", "comments": [], "page_ratings": [], "corrections": [], "confirmations": []}
            if fb_path.exists():
                data.update(json.loads(fb_path.read_text(encoding="utf-8")))
            data = fn(data)
            data["updated"] = time.strftime("%Y-%m-%dT%H:%M:%S")
            from ..pipeline.store import atomic_write_text

            atomic_write_text(fb_path, json.dumps(data, ensure_ascii=False, indent=1))
        return fb_path

    # ---------- 刪除、撤回與保留期限 ----------
    def _doc_id(self, job_id: str) -> Optional[str]:
        """這份檔案的 doc_id（原檔內容的 SHA-256，墓碑用來擋「同一份檔案」）：讀①的產物；①還沒做完 → 自己算原檔的雜湊。"""
        job_dir = self.root / job_id
        try:
            doc = json.loads((job_dir / "artifacts" / "s1" / "source_doc.json").read_text(encoding="utf-8"))
            if isinstance(doc, dict) and isinstance(doc.get("doc_id"), str):
                return doc["doc_id"]
        except (OSError, ValueError):
            pass
        try:
            import hashlib

            source = self._job_state(job_id).get("source")
            if not source:
                return None
            h = hashlib.sha256()
            with open(job_dir / source, "rb") as f:
                for chunk in iter(lambda: f.read(1 << 20), b""):
                    h.update(chunk)
            return h.hexdigest()
        except OSError:
            return None

    def _forget_learning(self, job_id: str, reason: str) -> None:
        """同步（回應之前）：寫墓碑、刪掉帳本／影子／群組索引裡這份工作的列（ledger 鎖內，一直等）。"""
        from ..learn import ledger

        ledger.forget_job(job_id, self._doc_id(job_id), reason=reason, root=self.learn_root)

    def forget_dataset(self, job_id: str) -> int:
        """刪回饋資料庫裡這份工作的原檔副本與回饋檔（<回饋根目錄>/samples/<工作>__*）。回傳刪了幾個檔。
        在這份工作的回饋庫鎖裡做：同時有人在寫（評分、快速檢查同步）也不會刪到一半又被寫回來。"""
        if self.feedback_root is None or not _safe_id(job_id):
            return 0
        samples = self.feedback_root / "samples"
        with self.lock:
            lock = self._dataset_locks.setdefault(job_id, threading.Lock())
        n = 0
        with lock:
            if not samples.is_dir():
                return 0
            for f in samples.glob(f"{job_id}__*"):
                try:
                    if f.is_dir():
                        shutil.rmtree(f)
                    else:
                        f.unlink()
                    n += 1
                except FileNotFoundError:
                    pass
        return n

    def set_consent(self, job_id: str, *, learn: Optional[bool] = None, keep_copy: Optional[bool] = None,
                    cloud: Optional[bool] = None) -> dict[str, Any]:
        """補開或撤回同意（給 mortise/learn/consent.py 與端點用；補抄帳本由收集站接著做）。回傳更新後的 consent。
        撤回在回應之前同步做完：learn → 寫墓碑、刪帳本列（先做，再改 job.json）；keep_copy → forget_dataset()。
        補開：區網上傳的工作一律不行（丟 PermissionError）；learn → 解除墓碑；keep_copy → 補做 _to_dataset()。"""
        if not self.exists(job_id):
            raise KeyError(job_id)
        changes = {k: bool(v) for k, v in (("learn", learn), ("keep_copy", keep_copy), ("cloud", cloud)) if v is not None}
        state = self._job_state(job_id)
        before = self.consent_of(state)
        turning_on = [k for k, v in changes.items() if v and not before[k]]
        if turning_on and before["origin"] == "lan":
            raise PermissionError("區網上傳的工作不能替上傳的人補開同意。")
        if changes.get("learn") is False:  # 先寫墓碑：每個寫帳本的人都先查墓碑，從這一刻起不會再抄進去
            self._forget_learning(job_id, "withdraw")
        with _state_lock(self.root / job_id):  # 讀、改、寫 job.json 的這段時間，正在跑的流水線不能寫回
            pipe = self.pipeline(job_id)
            c = dict(pipe.state.get("consent") or {})
            c.setdefault("origin", before["origin"])
            c.setdefault("at", before["at"])
            for k in CONSENT_KEYS:
                c[k] = bool(changes.get(k, before[k]))
            pipe.state.update({"consent": c, "allow_training": c["keep_copy"]})
            pipe._consent_from_disk = False
            pipe._save_state()
        if changes.get("keep_copy") is False:  # job.json 先改成不保留（寫回饋庫的人在鎖裡會再查一次），再刪副本
            self.forget_dataset(job_id)
        if changes.get("learn") is True and not before["learn"]:
            from ..learn import tombstones

            tombstones.lift(job_id, self._doc_id(job_id), self.learn_root)
        if changes.get("keep_copy") is True and not before["keep_copy"]:
            self._to_dataset(job_id, {})
        out = self.consent_of(pipe.state)
        self.emit("consent", job=job_id, **{k: out[k] for k in CONSENT_KEYS})
        return out

    def deletable(self, job_id: str) -> bool:
        """可以送刪除：工作還在，或之前的刪除沒做完（對外已經當作不存在，但資料夾還在、可以重做）。"""
        return _safe_id(job_id) and (self.root / job_id / "job.json").exists()

    def delete(self, job_id: str) -> None:
        """刪除工作（等同三項同意全部撤回再刪除，規格 3.5）。回應之前同步做完（規格 2.4）：
        寫墓碑、刪帳本列 → 花費帳本裡這份工作改記 "deleted" → 刪回饋資料庫的副本 → 刪工作資料夾。
        還在處理中的工作：先標記（對外立刻當作不存在，API 一律回 404），流水線在下一個階段開始前中止，
        停下來後馬上刪除檔案；跑完的那一刻不發「跑完」事件（見 _run 的 finally）。
        前三步任何一步失敗（審查 F2：原本只記 log、照樣刪資料夾、回 204，之後再也沒有人能清）：三步都試過之後
        丟 DeleteIncomplete，工作資料夾留著、仍標記為刪除中（對外不存在）；再呼叫一次 delete() 從頭重做（每一步都可以重做），
        沒有人再送刪除時，purge_expired() 也會重試。"""
        if not self.deletable(job_id):
            return
        with self.lock:
            # 先標記：從這一刻起，流水線的下一個階段不會開始、_run 的 finally 不發事件、API 當作不存在
            self.deleting.add(job_id)
            self.forgotten.discard(job_id)
        failed: list[str] = []
        for step, fn in (("帳本", lambda: self._forget_learning(job_id, "delete")),
                         ("花費帳本", lambda: self.cost_ledger().mark_deleted(job_id)),
                         ("回饋資料庫", lambda: self.forget_dataset(job_id))):
            try:
                fn()
            except Exception as e:  # noqa: BLE001 —— 一步失敗不擋下一步（能清的先清）；最後回報沒做完
                log.error("刪除工作時清%s失敗（%s）；工作資料夾先留著，之後會再試。", step, type(e).__name__)
                failed.append(step)
        if failed:
            raise DeleteIncomplete("、".join(failed))
        with self.lock:
            self.forgotten.add(job_id)
            running = job_id in self.running  # 還在跑：交給 _run 的 finally 刪（它看到 forgotten 才刪）
        if not running:
            self._remove(job_id)

    def _remove(self, job_id: str) -> None:
        shutil.rmtree(self.root / job_id, ignore_errors=True)
        with self.lock:
            self.progress.pop(job_id, None)
            self.deleting.discard(job_id)
            self.forgotten.discard(job_id)
            self.waiting.pop(job_id, None)

    def purge_expired(self, now: Optional[float] = None) -> list[str]:
        now = now or time.time()
        removed = []
        for d in list(self.root.iterdir()):  # 先列好：迴圈裡會刪資料夾
            if self.feedback_root is not None and d.resolve() == self.feedback_root.resolve():
                continue  # 回饋資料庫是使用者同意保存的資料，不跟著工作過期
            state = d / "job.json"
            if d.name in self.running:
                continue
            if d.name in self.deleting and d.name not in self.forgotten:
                # 之前的刪除沒做完（清學習紀錄失敗）、也沒有人再送刪除：在這裡重試，不論過期與否；還是失敗就下次再試
                try:
                    self.delete(d.name)
                    removed.append(d.name)
                except DeleteIncomplete:
                    pass
                continue
            if not state.exists():
                # 沒有 job.json 的工作目錄（例如刪除工作的同時有回答寫進來，留下 labels/）：超過保留期限也一起刪
                try:
                    stale = d.is_dir() and _safe_id(d.name) and now - d.stat().st_mtime > self.retention_s
                except OSError:
                    stale = False
                if stale:
                    shutil.rmtree(d, ignore_errors=True)
                    removed.append(d.name)
                continue
            try:
                created = json.loads(state.read_text(encoding="utf-8")).get("created_at") or state.stat().st_mtime
            except Exception:
                created = state.stat().st_mtime
            if now - created > self.retention_s:
                shutil.rmtree(d, ignore_errors=True)
                self.progress.pop(d.name, None)
                removed.append(d.name)
        return removed


_AUTO_QUADS = "auto_quads.json"  # 工作目錄裡：每一頁第一次自動偵測的四角快照（使用者拉過四角後，②的產物就只剩使用者的四角）


def _load_spec(pipe: Pipeline, page: int):
    from ..artifacts import PageSpec

    name = f"s2/page-{page + 1:03d}"
    try:
        if not pipe.store.has(name):
            return None
        return pipe.store.load(name, PageSpec)
    except Exception:
        return None


def _corners_usable(pipe: Pipeline, c: Correction) -> bool:
    """這張四角修正單②會不會採用（同一套檢查：四個有限的 [x, y]、不自我交叉、不太小、不離畫面太遠）。"""
    from ..stages.s2_page import _user_corners

    spec = _load_spec(pipe, c.page_index or 0)
    size = tuple(spec.source_size) if spec is not None and spec.source_size else None
    return _user_corners([c], size) is not None


def _auto_quads(pipe: Pipeline) -> dict[str, Any]:
    try:
        return json.loads((pipe.dir / _AUTO_QUADS).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def corners_snapshot(pipe: Pipeline, c: Correction) -> Optional[dict[str, Any]]:
    """使用者拖過四角時，系統自動偵測的頁面四角（校準「什麼時候該請使用者確認」用）：
    四角（原圖像素）、怎麼來的、status、信心值、各角誤差、當時是否請使用者確認、原圖大小，
    以及使用者的四角與系統的差（最大位移，像素）與是否在容許範圍內（quad_max_corner_err_frac × 對角線，與②判斷要不要確認的門檻相同）。
    ②的產物是自動偵測的結果時，順便存一份到工作目錄（auto_quads.json）；之後再拖四角時（②的產物已經是使用者上一次的四角），
    改用那份快照，另記 previous_user_corners（使用者上一次的四角），不把使用者自己的值當成「系統當時信心 1.0 的四角」。
    還沒有②的產物（還沒處理到），或②的產物已是使用者的四角、又沒有自動偵測的快照時，回傳 None。"""
    import math

    page = c.page_index or 0
    spec = _load_spec(pipe, page)
    if spec is None:
        return None
    sys_c = [[float(p.x), float(p.y)] for p in spec.source_corners]
    size = list(spec.source_size) if spec.source_size else None
    if spec.quad_method == "user":
        auto = _auto_quads(pipe).get(str(page))
        if not auto:
            return None
        snap: dict[str, Any] = {**auto, "previous_user_corners": sys_c}
    else:
        snap = {
            "corners": sys_c, "method": spec.quad_method, "status": spec.quad_status, "confidence": float(spec.quad_confidence),
            "corner_error_px": list(spec.quad_corner_error_px) or None, "needs_review": bool(spec.quad_needs_review),
            "review_reason": spec.quad_review_reason, "dewarp_source": spec.dewarp_source or None, "source_size": size,
        }
        try:
            quads = _auto_quads(pipe)
            quads[str(page)] = snap
            (pipe.dir / _AUTO_QUADS).write_text(json.dumps(quads, ensure_ascii=False, indent=1), encoding="utf-8")
        except OSError:
            pass
        snap = dict(snap)
    base = snap.get("corners") or sys_c
    size = snap.get("source_size") or size
    try:
        from ..stages.s2_page import _user_corners

        user = _user_corners([c], tuple(size) if size else None) or []  # 與②相同的檢查與排序（左上、右上、右下、左下）
        if len(user) == 4:
            shift = [math.dist(a, b) for a, b in zip(base, user)]
            snap["shift_px"] = [round(v, 2) for v in shift]
            if size:
                frac = 0.01
                try:
                    frac = float(pipe.cfg.section("page").get("quad_max_corner_err_frac", 0.01))
                except Exception:
                    pass
                snap["within_tolerance"] = max(shift) <= frac * math.hypot(*size)
    except (TypeError, ValueError):
        pass
    return snap


def _feedback_entry(pipe: Pipeline, feedback: dict[str, Any]) -> dict[str, Any]:
    """一筆網頁回饋 → 回饋庫的格式（與匯出回饋包相同的轉法）。元素的回饋查出元素當時的值與信心值。"""
    from ..eval.feedback import feedback_from_job

    resolver = None
    if feedback.get("element_id") and (feedback.get("correct") is not None or feedback.get("tags")):
        try:
            from ..eval.feedback import resolve_value
            from ..eval.runner import load_artifacts

            arts = load_artifacts(pipe)
            resolver = lambda stage, field, eid, page: resolve_value(arts, stage, field, eid, page)  # noqa: E731
        except Exception:  # noqa: BLE001 —— 產物讀不出來：照樣收，只是沒有信心值
            resolver = None
    fb = feedback_from_job(pipe.state.get("filename") or "upload", [feedback], [], {}, resolver=resolver).to_dict()
    return {k: fb.get(k, []) for k in ("comments", "page_ratings", "confirmations", "issues")}


def _append_snapshots(pipe: Pipeline, items: list[dict[str, Any]]) -> None:
    """修正單連同系統當時的值，每行一筆追加到工作目錄 feedback/corrections.jsonl（eval.feedback.correction_snapshots 讀）。"""
    rows = [{k: it.get(k) for k in ("id", "field", "page_index", "element_id", "system_value", "system_confidence")} for it in items if it.get("id") and "system_value" in it]
    if not rows:
        return
    try:
        folder = pipe.dir / "feedback"
        folder.mkdir(exist_ok=True)
        with (folder / "corrections.jsonl").open("a", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False, default=str) + "\n")
    except OSError:
        pass


def _safe_id(job_id: str) -> bool:
    return bool(job_id) and all(ch.isalnum() or ch == "-" for ch in job_id) and len(job_id) <= 64


def stage_names() -> dict[int, str]:
    return dict(STAGE_NAMES)
