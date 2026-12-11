#!/usr/bin/env python3 -I
"""隔离模式下运行分析器故障注入自检，见 drill/selftest_faults.py。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from drill.selftest_faults import main  # noqa: E402

if __name__ == '__main__':
    main(sys.argv[1] if len(sys.argv) > 1 else 'runs/smoke')
