#!/usr/bin/env bash
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export PYTHONUTF8=1

if [ ! -f "$DIR/cli/open_panel.py" ]; then
  echo "请先把整个 Zero Dex 压缩包解压到文件夹，再运行 start-panel.sh。"
  exit 1
fi

PYTHON_BIN=""
for candidate in python3 python; do
  if command -v "$candidate" >/dev/null 2>&1; then
    if "$candidate" -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >/dev/null 2>&1; then
      PYTHON_BIN="$candidate"
      break
    fi
  fi
done

if [ -z "$PYTHON_BIN" ]; then
  echo "未找到 Python 3.10 或更高版本，请先安装 Python 3.10+。"
  exit 1
fi

exec "$PYTHON_BIN" -B "$DIR/cli/open_panel.py" "$@"
