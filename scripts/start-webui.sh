#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
HOST="${WEBUI_HOST:-127.0.0.1}"
PORT="${WEBUI_PORT:-8766}"
echo "启动本地 WebUI: http://${HOST}:${PORT}/"
exec python3 -m webui.server --host "${HOST}" --port "${PORT}"
