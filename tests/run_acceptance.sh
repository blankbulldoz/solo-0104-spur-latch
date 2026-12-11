#!/usr/bin/env bash
# 岔栓 SpurLatch 恢复验收一键复跑入口（无第三方依赖）。
# 用法: bash tests/run_acceptance.sh [传给 recovery_acceptance.py 的参数...]
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
cd "$ROOT"

PYTHON_BIN="${PYTHON:-python3}"
exec "$PYTHON_BIN" "$HERE/recovery_acceptance.py" "$@"
