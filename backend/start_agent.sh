#!/usr/bin/env bash

set -euo pipefail

AGENT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$AGENT_DIR"

if ! command -v python3 >/dev/null 2>&1; then
    echo "错误：未找到 python3。请安装 Python 3.10～3.13。" >&2
    exit 1
fi
if ! command -v ffmpeg >/dev/null 2>&1 ||
   ! command -v ffprobe >/dev/null 2>&1; then
    echo "错误：未找到 ffmpeg 或 ffprobe。Ubuntu 请运行：sudo apt install -y ffmpeg" >&2
    exit 1
fi
export MCAP_FFMPEG="${MCAP_FFMPEG:-$(command -v ffmpeg)}"
export MCAP_FFPROBE="${MCAP_FFPROBE:-$(command -v ffprobe)}"

if [ ! -d ".venv" ]; then
    echo "正在创建 Python 虚拟环境 .venv ..."
    python3 -m venv .venv
fi

source .venv/bin/activate

echo "正在检查并安装 Python 依赖 ..."
python -m pip install --disable-pip-version-check -r requirements.txt

python -m uvicorn backend:app --host 127.0.0.1 --port 8765 &
AGENT_PID=$!

cleanup() {
    kill "$AGENT_PID" 2>/dev/null || true
}
trap cleanup EXIT INT TERM

for _ in $(seq 1 30); do
    sleep 1
    if ! kill -0 "$AGENT_PID" 2>/dev/null; then
        wait "$AGENT_PID"
        exit $?
    fi
    if curl --fail --silent http://127.0.0.1:8765/api/health >/dev/null; then
        echo ""
        echo "===================="
        echo "MCAP Agent started"
        echo ""
        echo "Local API:"
        echo "http://127.0.0.1:8765"
        echo "===================="
        wait "$AGENT_PID"
        exit $?
    fi
done

echo "MCAP Agent 健康检查失败。" >&2
exit 1
