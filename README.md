# MCAP 质检工作台

本机网页用于检查 MCAP 采集文件。后端负责读取 MCAP 和生成报告，前端提供原地校验及上传入口。
真实录制、历史报告和运行目录单独保存在本机。

- 后端：在 backend 目录安装 web_requirements.txt 中的依赖；FFmpeg 和 FFprobe 需在 PATH。运行 `python -m uvicorn backend:app --host 127.0.0.1 --port 8765`。
- 前端：在 frontend 目录安装 pnpm 依赖，运行 `pnpm exec vinext dev --host localhost --port 3000`。
- 网页使用「读取目录」列出本机后端返回的待检目录，选中 MCAP 后直接读取原文件。
- 报告区分 PASS、FAIL、CHECK、N/A。不同设备和录制配置需核对判定阈值。
