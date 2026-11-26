#!/usr/bin/env bash
set -euo pipefail

AGENT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PARENT_DIR="$(dirname "$AGENT_DIR")"
ARCHIVE="${1:-$PARENT_DIR/mcap-agent-linux.tar.gz}"

tar -czf "$ARCHIVE" \
  --exclude="mcap-agent/.venv" \
  --exclude="mcap-agent/web_data" \
  --exclude="mcap-agent/__pycache__" \
  --exclude="mcap-agent/*.pyc" \
  --exclude="mcap-agent/*.log" \
  --exclude="mcap-agent/.git" \
  -C "$PARENT_DIR" mcap-agent

echo "已生成：$ARCHIVE"
