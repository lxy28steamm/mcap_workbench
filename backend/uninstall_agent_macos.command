#!/bin/bash
set -euo pipefail

PLIST_FILE="$HOME/Library/LaunchAgents/com.mcap.local-agent.plist"
launchctl bootout "gui/$(id -u)" "$PLIST_FILE" 2>/dev/null || true
if [ -f "$PLIST_FILE" ]; then
  rm "$PLIST_FILE"
fi

echo "MCAP Agent 自启动服务已移除。Agent 程序、虚拟环境和 web_data 均已保留。"
read -r -p "按回车退出..."
