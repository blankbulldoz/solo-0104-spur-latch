#!/usr/bin/env python3 -I
"""隔离模式下对已有运行目录重新分析的启动器，见 run_drill.py。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from drill.analyze_cli import main  # noqa: E402

if __name__ == '__main__':
    main()
