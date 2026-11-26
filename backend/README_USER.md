# MCAP 本地 Agent 用户指南

MCAP Data Processing Workspace 的处理全部在用户电脑本地完成。工作台页面
由本机 Agent 在 `http://127.0.0.1:8765` 直接提供，无需联网；也支持额外
部署公网前端（如 Vercel）供多台电脑共用。

MCAP 文件不会上传到任何服务器；视频导出、质量检测和 LeRobot 转换均在本机完成。

## 日常使用

Agent 只需安装一次。安装完成后会在用户登录系统时自动运行。以后不需要打开终端：

1. 打开工作台：<http://127.0.0.1:8765>
2. 确认页面顶部显示“本地 Agent 已连接”。
3. 选择本机 MCAP 文件并开始处理。

页面由本机 Agent 直接提供，不需要联网。若另外部署了公网前端（如 Vercel），
也可以使用该公网地址。

可随时打开 <http://127.0.0.1:8765/api/health> 检查 Agent 状态。

## Linux / Ubuntu：一次安装

先安装系统依赖：

```bash
sudo apt update
sudo apt install -y python3 python3-venv python3-pip ffmpeg
```

解压后运行一次安装器：

```bash
tar -xzf mcap-agent-linux.tar.gz
cd mcap-agent
chmod +x install_agent_linux.sh
./install_agent_linux.sh
```

安装器会创建 `.venv`、安装 Python 依赖，并注册
`systemd --user` 服务。查看状态：

```bash
systemctl --user status mcap-agent
```

移除自启动但保留所有任务数据：

```bash
./uninstall_agent_linux.sh
```

## Windows：一次安装

环境要求：

- Python 3.10～3.13 64 位，并加入 PATH；
- 完整版 FFmpeg（包含 `ffmpeg` 和 `ffprobe`），并将 `bin` 目录加入 PATH；
- Windows PowerShell。

解压 Agent 后，右键 `install_agent_windows.ps1`，选择“使用 PowerShell
运行”。如果系统阻止脚本，可打开 PowerShell，在 Agent 目录执行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File ".\install_agent_windows.ps1"
```

安装器会注册当前用户登录时运行的计划任务 `MCAP Local Agent`，支持中文和
带空格路径。卸载自启动可运行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File ".\uninstall_agent_windows.ps1"
```

当前不提供未经验证的单文件 EXE。

## macOS：一次安装

先安装 Python 3 和 FFmpeg。没有 FFmpeg 时：

```bash
brew install ffmpeg
```

解压后双击 `install_agent_macos.command`。如果 macOS 首次阻止运行，可在
Finder 中右键该文件并选择“打开”。安装器会注册用户级 LaunchAgent。

移除自启动但保留任务数据时，双击 `uninstall_agent_macos.command`。

## 手动恢复

自动启动异常时仍可使用原有脚本临时启动：

- Linux：`./start_agent.sh`
- Windows：双击 `start_agent_windows.bat`
- macOS：双击 `start_agent_macos.command`

## 常见问题

- 公网前端地址打不开（例如 `*.vercel.app` 连接超时）：这类域名在部分网络
  环境下会被 DNS 污染或 IP 封锁，与 Agent 本身无关。先确认
  <http://127.0.0.1:8765/api/health> 正常，然后直接用本机页面
  <http://127.0.0.1:8765> 即可，功能完全一致，不需要额外部署。
- 页面显示“本地 Agent 未启动”：先打开健康检查地址；如果打不开，检查
  8765 端口是否被其他程序占用。
- 健康地址正常但网页无法连接：允许浏览器访问本地网络，关闭拦截 localhost
  的扩展，并更新到最新版 Agent。
- 视频不能播放：确认任务结果目录中的 MP4 已生成，并用下载按钮验证文件。
- LeRobot 失败：数据至少需要一路 `foxglove.CompressedVideo`；相机 Topic 名称
  不受限制。双目数据会自动识别并同步，若左右相机时间戳相差过大，转换器会拒绝
  该 episode，避免生成错帧数据。确认 `ffmpeg` 和 `ffprobe` 都已加入 PATH。

任务、MCAP 副本和结果位于 `web_data/jobs`。安装、升级和卸载自启动均不会删除
该目录。
