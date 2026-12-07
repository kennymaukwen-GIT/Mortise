"""Mortise 學習系統（規格 docs/design/learning-system.md）。

把流水線裡「候選已經量好、只差選哪一個」的判斷點變成可以學的：使用者平常改掉的錯，夜裡整理成教材、訓練小模型、
考過關卡才換上、不滿意一鍵退回。這個套件只在流水線外面工作（帳本、墓碑、鎖、教材、訓練、關卡、倉庫、六個站、指令列）：

- 它不屬於引擎：改這裡的程式不會讓引擎版本改變（mortise/engine.py 的 _SRC_EXCLUDE 排除了 learn）。
- 引擎（mortise/ 底下除了 api、eval、learn、cli.py）不可以 import 這個套件；只有 mortise/api 與指令列會呼叫它。
- 伺服器程序永遠不 import scikit-learn（訓練在子程序）。

地基交付給各站共用的合約模組：paths、settings、schema、ledger、locks、tombstones、active、busy、groups、health
（另有 boot、rerun 由伺服器那一條做）。站與站之間只透過這些模組溝通；要改合約先回報，不要各改各的。

這個檔刻意不 import 任何東西：python -m mortise.learn 與 import 子模組時都不會連帶載入用不到的東西。
"""
