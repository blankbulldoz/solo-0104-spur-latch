#!/usr/bin/env python3 -I
"""演练启动器：在隔离模式（-I）下显式把仓库根加入 sys.path 后转交 drill 包。

这样既满足“用 -I 运行、不依赖当前目录或环境变量”的隔离要求，又能从任意
工作目录启动。等价手工命令：

    python3 -I /workspace/run_drill.py [--run-dir DIR]
    python3 -I /workspace/analyze_run.py <RUN_DIR>
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from drill.run_drill import main  # noqa: E402

if __name__ == '__main__':
    main()
