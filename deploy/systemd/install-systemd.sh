#!/usr/bin/env bash
# 将 deploy/systemd/*.tpl 渲染并安装到当前用户的 ~/.config/systemd/user/
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "$0")/../.." && pwd)"
PYTHON_BIN="${PYTHON_BIN:-$(command -v python3)}"
PUBLIC_HOSTNAME="${PUBLIC_HOSTNAME:-bot.example.com}"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"

mkdir -p "$UNIT_DIR"

for tpl in "$PROJECT_DIR"/deploy/systemd/*.tpl; do
  name="$(basename "$tpl" .tpl)"
  sed \
    -e "s|__PROJECT_DIR__|${PROJECT_DIR}|g" \
    -e "s|__PYTHON_BIN__|${PYTHON_BIN}|g" \
    -e "s|__PUBLIC_HOSTNAME__|${PUBLIC_HOSTNAME}|g" \
    "$tpl" > "${UNIT_DIR}/${name}"
  echo "Installed ${UNIT_DIR}/${name}"
done

cp "$PROJECT_DIR/deploy/systemd/hakimi-web2api-keepalive.timer" "${UNIT_DIR}/"
systemctl --user daemon-reload
echo ""
echo "已完成渲染。常用启动命令："
echo "  systemctl --user enable --now hakimi-bot.service hakimi-webui.service"
echo "如需启用公网 WebUI，请先设置 PUBLIC_HOSTNAME=your.domain.com 重新执行本脚本。"
