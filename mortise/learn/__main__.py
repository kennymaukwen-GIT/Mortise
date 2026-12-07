"""學習系統的指令列：python -m mortise.learn <子指令> …

子指令由各站的模組提供（cli_evaluate、cli_data、cli_train、cli_deploy、cli_collect、cli_retrain，依這個順序）。
每個模組有 register(subparsers)：自己加子指令，並用 set_defaults(func=fn) 指定要跑的函式，fn(args) 回傳結束碼。
- 模組檔案還不存在（那一站還沒交）→ 略過。
- 檔案存在但 import 失敗 → 照樣丟出錯誤（不要把壞掉的程式藏起來）。
- 一開始把 MORTISE_PIPELINE_AI 設成 "off"（直接設，不是有就不設）：學習的子指令預設不花錢、結果可重現；
  需要回放的子指令自己改成 "replay"。
"""

from __future__ import annotations

import argparse
import importlib
import os
import sys
from pathlib import Path
from typing import Optional

CLI_MODULES = ("cli_evaluate", "cli_data", "cli_train", "cli_deploy", "cli_collect", "cli_retrain")

_HERE = Path(__file__).resolve().parent


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m mortise.learn",
        description="Mortise 學習系統：評測、建教材、訓練、上線、收集、再訓練。每個子指令的說明請加 --help。",
    )
    sub = parser.add_subparsers(dest="command", metavar="<子指令>")
    for name in CLI_MODULES:
        if not (_HERE / f"{name}.py").is_file() and not (_HERE / name / "__init__.py").is_file():
            continue
        mod = importlib.import_module(f"mortise.learn.{name}")
        reg = getattr(mod, "register", None)
        if not callable(reg):
            raise RuntimeError(f"mortise.learn.{name} 沒有 register(subparsers)")
        reg(sub)
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    os.environ["MORTISE_PIPELINE_AI"] = "off"
    parser = build_parser()
    args = parser.parse_args(argv)
    fn = getattr(args, "func", None)
    if fn is None:
        parser.print_help()
        return 0 if args.command is None else 2
    rc = fn(args)
    return int(rc or 0)


if __name__ == "__main__":
    sys.exit(main())
