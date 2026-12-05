"""python -m mortise …：與命令列的 mortise 相同（見 cli.py），例如 python -m mortise serve --lan。"""

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
