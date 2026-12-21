#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
if [ ! -f bot.env ]; then
  echo "[错误] 未找到 bot.env，请先运行 ./scripts/setup.sh" >&2
  exit 1
fi
exec python3 bot_runner.py start "$@"
