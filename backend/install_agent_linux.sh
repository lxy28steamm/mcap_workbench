#!/usr/bin/env bash
set -euo pipefail

AGENT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SERVICE_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
SERVICE_FILE="$SERVICE_DIR/mcap-agent.service"

if ! command -v python3 >/dev/null 2>&1; then
  echo "错误：未找到 python3。Ubuntu 请运行：sudo apt install -y python3 python3-venv python3-pip" >&2
  exit 1
fi
if ! command -v ffmpeg >/dev/null 2>&1 ||
   ! command -v ffprobe >/dev/null 2>&1; then
  echo "错误：未找到 ffmpeg 或 ffprobe。Ubuntu 请运行：sudo apt install -y ffmpeg" >&2
  exit 1
fi
FFMPEG_BIN="$(command -v ffmpeg)"
FFPROBE_BIN="$(command -v ffprobe)"
if ! command -v systemctl >/dev/null 2>&1; then
  echo "错误：当前系统不支持 systemd 用户服务，请使用 ./start_agent.sh。" >&2
  exit 1
fi

cd "$AGENT_DIR"
if [ ! -x ".venv/bin/python" ]; then
  echo "正在创建 Python 虚拟环境..."
  python3 -m venv .venv
fi

echo "正在安装 Agent 依赖..."
".venv/bin/python" -m pip install --disable-pip-version-check -r requirements.txt

mkdir -p "$SERVICE_DIR"
cat >"$SERVICE_FILE" <<EOF
[Unit]
Description=MCAP Local Data Processing Agent
After=default.target

[Service]
Type=simple
WorkingDirectory=$AGENT_DIR
ExecStart=$AGENT_DIR/.venv/bin/python -m uvicorn backend:app --host 127.0.0.1 --port 8765
Environment="MCAP_FFMPEG=$FFMPEG_BIN"
Environment="MCAP_FFPROBE=$FFPROBE_BIN"
Restart=on-failure
RestartSec=3

[Install]
WantedBy=default.target
EOF

systemctl --user daemon-reload
systemctl --user enable --now mcap-agent.service

echo "正在检查 Agent..."
for _ in $(seq 1 30); do
  if systemctl --user is-active --quiet mcap-agent.service &&
     curl --fail --silent http://127.0.0.1:8765/api/health >/dev/null; then
    echo "安装完成。Agent 已启动，并将在以后登录系统时自动运行。"
    echo "健康检查：http://127.0.0.1:8765/api/health"
    echo "工作台：https://mcap-web-sandy.vercel.app"
    exit 0
  fi
  sleep 1
done

echo "Agent 未通过健康检查，最近日志如下：" >&2
echo "如果提示 8765 端口被占用，请先关闭之前手动运行的 start_agent.sh，再重新执行安装器。" >&2
systemctl --user status mcap-agent.service --no-pager >&2 || true
exit 1
