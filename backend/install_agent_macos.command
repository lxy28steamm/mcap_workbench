#!/bin/bash
set -euo pipefail

AGENT_DIR="$(cd "$(dirname "$0")" && pwd)"
PLIST_DIR="$HOME/Library/LaunchAgents"
PLIST_FILE="$PLIST_DIR/com.mcap.local-agent.plist"
LOG_DIR="$HOME/Library/Logs/MCAPAgent"

if ! command -v python3 >/dev/null 2>&1; then
  echo "错误：未找到 python3，请先安装 Python 3.10～3.13。"
  read -r -p "按回车退出..."
  exit 1
fi
if ! command -v ffmpeg >/dev/null 2>&1 ||
   ! command -v ffprobe >/dev/null 2>&1; then
  echo "错误：未找到 ffmpeg 或 ffprobe，请先运行：brew install ffmpeg"
  read -r -p "按回车退出..."
  exit 1
fi
export MCAP_FFMPEG="$(command -v ffmpeg)"
export MCAP_FFPROBE="$(command -v ffprobe)"

cd "$AGENT_DIR"
if [ ! -x ".venv/bin/python" ]; then
  echo "正在创建 Python 虚拟环境..."
  python3 -m venv .venv
fi

echo "正在安装 Agent 依赖..."
".venv/bin/python" -m pip install --disable-pip-version-check -r requirements.txt
mkdir -p "$PLIST_DIR" "$LOG_DIR"

AGENT_DIR="$AGENT_DIR" PLIST_FILE="$PLIST_FILE" LOG_DIR="$LOG_DIR" python3 <<'PY'
import os
import plistlib

agent_dir = os.environ["AGENT_DIR"]
payload = {
    "Label": "com.mcap.local-agent",
    "ProgramArguments": [
        os.path.join(agent_dir, ".venv", "bin", "python"),
        "-m", "uvicorn", "backend:app",
        "--host", "127.0.0.1", "--port", "8765",
    ],
    "WorkingDirectory": agent_dir,
    "EnvironmentVariables": {
        "PATH": os.pathsep.join([
            os.path.dirname(os.environ["MCAP_FFMPEG"]),
            "/usr/local/bin",
            "/usr/bin",
            "/bin",
            "/usr/sbin",
            "/sbin",
        ]),
        "MCAP_FFMPEG": os.environ["MCAP_FFMPEG"],
        "MCAP_FFPROBE": os.environ["MCAP_FFPROBE"],
    },
    "RunAtLoad": True,
    "KeepAlive": {"SuccessfulExit": False},
    "StandardOutPath": os.path.join(os.environ["LOG_DIR"], "agent.log"),
    "StandardErrorPath": os.path.join(os.environ["LOG_DIR"], "agent-error.log"),
}
with open(os.environ["PLIST_FILE"], "wb") as handle:
    plistlib.dump(payload, handle)
PY

launchctl bootout "gui/$(id -u)" "$PLIST_FILE" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST_FILE"
launchctl enable "gui/$(id -u)/com.mcap.local-agent"
launchctl kickstart -k "gui/$(id -u)/com.mcap.local-agent"

echo "正在检查 Agent..."
for _ in $(seq 1 30); do
  if curl --fail --silent http://127.0.0.1:8765/api/health >/dev/null; then
    echo "安装完成。以后登录 macOS 后 Agent 会自动运行，无需打开终端。"
    open "https://mcap-web-sandy.vercel.app"
    exit 0
  fi
  sleep 1
done

echo "Agent 未通过健康检查，请查看：$LOG_DIR/agent-error.log"
read -r -p "按回车退出..."
exit 1
