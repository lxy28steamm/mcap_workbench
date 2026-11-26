@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
  echo 尚未安装 Agent，正在调用 PowerShell 安装脚本...
  powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install_agent_windows.ps1"
  if errorlevel 1 exit /b 1
)

where ffmpeg >nul 2>nul
if errorlevel 1 (
  echo 错误：未找到 FFmpeg。请安装 FFmpeg 并加入 PATH。
  pause
  exit /b 1
)

start "" "http://127.0.0.1:8765/"
".venv\Scripts\python.exe" -m uvicorn backend:app --host 127.0.0.1 --port 8765
if errorlevel 1 (
  echo Agent 启动失败。请检查 8765 端口是否被占用。
  pause
)
