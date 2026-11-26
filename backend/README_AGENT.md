# MCAP Agent

MCAP Agent 是只运行在用户电脑上的本地分析服务，提供 RGB、Depth、IMU
采集分析、视频导出、质量报告、LeRobot V3.0 转换和批量任务能力。

质量报告同时检查 IMU 数值有效性以及相机与 IMU 的时间戳同步情况。视频流存在
损坏或缺帧时，只要 FFmpeg 能生成可播放的 MP4，就保留可解码部分供预览；
API 的 `playback_notice` 和 `playback_issues` 字段应紧跟在视频组件下方展示，
而不是用完整性失败遮挡视频。

服务仅监听 `127.0.0.1:8765`。工作台页面由服务自身在 `/` 直接提供
（`web/index.html`，单文件、无构建步骤），因此不依赖任何公网托管平台，
也不会因为公网域名被 DNS 污染或 IP 封锁而打不开。如确有需要，仍可另行
部署公网前端指向本机 API。

MCAP、视频、报告和 LeRobot 数据均保存在本机的 `web_data/jobs`。

LeRobot V3.0 转换器会按 MCAP schema 自动发现相机，不再依赖固定 Topic。单目、
双目及更多同步相机均会分别输出为 `observation.images.left`、
`observation.images.right` 或 `observation.images.camera_n`；双目帧按时间戳同步，
不同步的 episode 会被明确拒绝，避免生成左右错帧的数据集。

## 推荐安装方式

面向普通用户时使用“一次安装、登录后自动运行”：

- Linux：`./install_agent_linux.sh`（systemd 用户服务）
- Windows：`install_agent_windows.ps1`（当前用户计划任务）
- macOS：`install_agent_macos.command`（LaunchAgent）

卸载器只移除自启动注册，不删除程序、`.venv` 或 `web_data`：

- `uninstall_agent_linux.sh`
- `uninstall_agent_windows.ps1`
- `uninstall_agent_macos.command`

完整用户步骤见 [README_USER.md](README_USER.md)。

## 手动启动与诊断

```bash
./start_agent.sh
curl http://127.0.0.1:8765/api/health
```

Windows 和 macOS 分别保留 `start_agent_windows.bat` 与
`start_agent_macos.command` 作为故障恢复入口。

CORS 允许 `https://*.vercel.app`、localhost 和 `127.0.0.1` 页面从当前电脑
访问，并支持浏览器 Private Network 预检。服务不得改为监听 `0.0.0.0`。

`/api/health` 同时检查 Python、转换脚本、`ffmpeg` 和 `ffprobe`。三个系统都要求
FFmpeg 的可执行文件位于 `PATH`，路径可以包含空格或中文。

`/api/health` 的 `ok` 为 `false` 时，页面顶部会显示“本地 Agent 异常”。最常见
的原因是 `ffmpeg` / `ffprobe` 为 `null`——PATH 里的条目指向了不存在的目录
（例如重装 FFmpeg 后目录名变化，PATH 未同步更新）。用 `where ffmpeg`
（Windows）或 `which ffmpeg`（Linux/macOS）确认，并修正 PATH 中失效的条目。
注意：服务进程继承的是**启动时**的环境变量，改完 PATH 必须重启服务才生效。

## Linux 分发包

```bash
chmod +x package_agent_linux.sh
./package_agent_linux.sh
```

打包默认排除 `.venv`、`web_data`、缓存、日志、Git 文件和临时任务数据。
