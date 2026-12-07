"""學習系統的啟動與關閉（只由 mortise/api 呼叫：伺服器的 _lifespan）。

start(jobs) 做的事（永不丟例外：學習系統出問題不能擋住轉檔服務）：
  1. 建學習資料夾（paths.ensure）、讀 learn.toml（settings.load；讀不懂就用預設並印出原因）。
  2. 檢查工作資料夾、回饋資料庫、學習資料夾是不是放在可能被 iCloud 同步的地方，有就印到終端機（規格 2.4）。
  3. learn.enabled 為真時：掛上觀察員（mortise.learn.observer.attach(jobs)，收集站的）、
     啟動夜間流程（mortise.learn.scheduler.start(jobs)，再訓練站的）。這兩個模組還不存在就略過。
stop() 卸下觀察員、停掉夜間流程（有的話）。warnings() 回傳 start() 算好的警告代碼（GET /api/learn/status 用）。
"""

from __future__ import annotations

import importlib
import logging
import sys
import threading
from typing import Any, Optional

log = logging.getLogger("mortise.learn.boot")

_LOCK = threading.Lock()
_WARNINGS: list[str] = []
_STARTED: list[Any] = []  # 已經啟動的模組（stop() 依相反順序關）

_WARNING_TEXT = {
    "icloud_path": "工作資料夾、回饋資料庫或學習資料夾放在「桌面」「文件」或 iCloud 雲碟底下，可能會被同步到雲端；"
                   "建議用 MORTISE_JOBS、MORTISE_FEEDBACK、MORTISE_LEARN 換到別的地方。",
}


def _optional(name: str) -> Optional[Any]:
    """匯入還不一定存在的模組（觀察員、夜間流程由別的站交付）。只有「這個模組本身不存在」才當作沒有；
    模組在、但裡面匯入別的東西失敗，照樣當錯誤記下來（不吞掉真正的錯）。"""
    try:
        return importlib.import_module(name)
    except ModuleNotFoundError as e:
        if e.name == name:
            return None
        raise


def _say(text: str) -> None:
    try:
        print(f"[Mortise 學習] {text}", file=sys.stderr)
    except Exception:  # noqa: BLE001
        pass


def start(jobs: Any) -> None:
    """伺服器啟動時呼叫一次。永不丟例外。"""
    from . import paths, settings

    with _LOCK:
        _WARNINGS.clear()
        try:
            root = paths.ensure()
        except Exception as e:  # noqa: BLE001
            log.warning("建立學習資料夾失敗（%s），學習系統這次不啟動。", type(e).__name__)
            _WARNINGS.append("learn_dir")
            return
        try:
            s = settings.load()  # 本身不丟例外：壞的設定用預設，原因在 s.warnings
        except Exception as e:  # noqa: BLE001
            _say(f"learn.toml 讀不懂（{type(e).__name__}），這次用預設值。")
            s = settings.defaults()
            _WARNINGS.append("settings")
        for text in getattr(s, "warnings", None) or []:
            _say(str(text))
            if "settings" not in _WARNINGS:
                _WARNINGS.append("settings")
        try:
            found = paths.sync_warnings([getattr(jobs, "root", None), getattr(jobs, "feedback_root", None), root])
        except Exception:  # noqa: BLE001
            found = []
        for code in found:
            if code not in _WARNINGS:
                _WARNINGS.append(code)
                _say(_WARNING_TEXT.get(code, code))
        if not s.learn.enabled:
            return
        for name, call in (("mortise.learn.observer", "attach"), ("mortise.learn.scheduler", "start")):
            try:
                mod = _optional(name)
                if mod is None or not hasattr(mod, call):
                    continue
                getattr(mod, call)(jobs)
                _STARTED.append(mod)
            except Exception as e:  # noqa: BLE001 —— 一個站壞了不影響另一個，也不影響轉檔
                log.warning("學習系統的 %s 啟動失敗（%s），略過。", name.rsplit(".", 1)[-1], type(e).__name__)
                if "start_failed" not in _WARNINGS:
                    _WARNINGS.append("start_failed")


def stop() -> None:
    """伺服器關閉時呼叫。永不丟例外。"""
    with _LOCK:
        while _STARTED:
            mod = _STARTED.pop()
            fn = getattr(mod, "detach", None) or getattr(mod, "stop", None)
            if fn is None:
                continue
            try:
                fn()
            except Exception as e:  # noqa: BLE001
                log.warning("學習系統的 %s 關閉時出錯（%s）。", mod.__name__.rsplit(".", 1)[-1], type(e).__name__)


def warnings() -> list[str]:
    """start() 算好的警告代碼（"icloud_path"、"settings"、"learn_dir"、"start_failed"）。"""
    with _LOCK:
        return list(_WARNINGS)
