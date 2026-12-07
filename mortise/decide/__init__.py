"""判斷點框架（規格第 2 節）：流水線裡「候選已經量好、只差選哪一個」的地方。

規則永遠先算好答案；這次執行的模型組裡有「這個判斷點 × 這一頁的輸入分組」的模型、輸入沒超出它看過的範圍、
而且它有把握，才由模型選。模型壞掉、不見、沒把握，就回到規則，跟沒有學習系統時一模一樣。

這個套件屬於引擎（納入引擎版本的 -src 原始碼指紋），只相依 numpy 與標準函式庫；
不可以 import mortise.config 或 mortise.learn（學習系統只能由 api 與指令列呼叫）。

  slots.py    判斷點登記表、特徵表、輸入分組
  model.py    模型包（mortise.model/2）的載入檢查、numpy 推論、範圍保護、模型組與判斷指紋
  runtime.py  choose()、commit()、override()、supersede()、note() 與追蹤收集器
  trace.py    追蹤旁檔（mortise.trace/2）
  s5_bold.py、s5_font.py  第一期的兩個判斷點
"""

from .model import EMPTY_MODELS, ActiveModel, ModelLoadError, ModelSet, fingerprint, load_models_file
from .runtime import Collector, Decision, choose, collecting, commit, evaluate, note, override, supersede
from .slots import GROUP_OF_INPUT, GROUPS, SLOTS, group_of

__all__ = [
    "EMPTY_MODELS", "ActiveModel", "ModelLoadError", "ModelSet", "fingerprint", "load_models_file",
    "Collector", "Decision", "choose", "collecting", "commit", "evaluate", "note", "override", "supersede",
    "GROUP_OF_INPUT", "GROUPS", "SLOTS", "group_of",
]
