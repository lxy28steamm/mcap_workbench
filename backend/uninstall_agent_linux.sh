#!/usr/bin/env bash
set -euo pipefail

SERVICE_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
SERVICE_FILE="$SERVICE_DIR/mcap-agent.service"

systemctl --user disable --now mcap-agent.service 2>/dev/null || true
if [ -f "$SERVICE_FILE" ]; then
  rm "$SERVICE_FILE"
fi
systemctl --user daemon-reload
systemctl --user reset-failed mcap-agent.service 2>/dev/null || true

echo "MCAP Agent 自启动服务已移除。Agent 程序、虚拟环境和 web_data 均已保留。"
