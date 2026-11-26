#!/bin/bash
set -euo pipefail

AGENT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$AGENT_DIR"

if ! command -v python3 >/dev/null 2>&1; then
  echo "未找到 python3，请先安装 Python 3.10～3.13。"
  read -r -p "按回车退出..."
  exit 1
fi
if ! command -v ffmpeg >/dev/null 2>&1; then
  echo "未找到 ffmpeg，请先运行：brew install ffmpeg"
  read -r -p "按回车退出..."
  exit 1
fi
if [ ! -d ".venv" ]; then
  python3 -m venv .venv
fi
source .venv/bin/activate
python -m pip install --disable-pip-version-check -r requirements.txt
open "http://127.0.0.1:8765/api/health" || true
python -m uvicorn backend:app --host 127.0.0.1 --port 8765
