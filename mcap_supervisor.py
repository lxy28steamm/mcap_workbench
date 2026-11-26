#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""
mcap 解析工具 - 常驻监管脚本
--------------------------------
由 Windows 计划任务 (McpWebLocal) 启动, 作为唯一常驻进程,
统一管理两个子进程:
  1) 反向代理 : python C:\Users\EDY\Desktop\mcap_web_proxy.py  -> 0.0.0.0:8080
  2) 前端      : node node_modules/vinext/dist/cli.js dev --port 3000 (IPv6 [::1]:3000)
任一子进程崩溃会自动重启 (最多连续 10 次, 仍失败则退出并写日志).
日志: C:\Users\EDY\Desktop\mcap_*.out.log

健壮性设计:
  - 使用 pythonw 运行 (无控制台窗口), 并通过 SetConsoleCtrlHandler 忽略
    所有控制台控制事件 (Ctrl+C / 窗口关闭 / 注销 / 关机), 避免被会话切换
    或睡眠唤醒时的 teardown 信号杀掉.
  - 单实例锁 (pidfile): 防止计划任务重复触发导致多份进程抢端口.
  - 启动前检查端口是否已被占用, 已占用则跳过该子进程.
"""
import os
import sys
import time
import signal
import subprocess

# --- 忽略所有控制台控制事件 (Win32), 使进程对 Ctrl+C/注销/关机免疫 ---
if sys.platform == "win32":
    try:
        import ctypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        _ctrl_handler = ctypes.WINFUNCTYPE(ctypes.BOOL, ctypes.DWORD)(
            lambda ctrl_type: True
        )
        kernel32.SetConsoleCtrlHandler(_ctrl_handler, True)
    except Exception:
        pass
# 即便在非 console 模式下也显式忽略 SIGINT/SIGBREAK
try:
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, signal.SIG_IGN)
except Exception:
    pass

DESKTOP = r"C:\Users\EDY\Desktop\mcap"  # 2026-09-16 工具链整体移入 Desktop\mcap\，勿再挪回根目录
WEB = os.path.join(DESKTOP, "mcap-web-src")
NODE = r"C:\Users\EDY\.workbuddy\binaries\node\versions\22.22.2-2"
NODE_EXE = os.path.join(NODE, "node.exe")
PY = r"C:\Users\EDY\.workbuddy\binaries\python\versions\3.13.12\python.exe"
PROXY = os.path.join(DESKTOP, "mcap_web_proxy.py")
FRONTEND_CLI = os.path.join(WEB, "node_modules", "vinext", "dist", "cli.js")
PIDFILE = os.path.join(DESKTOP, "mcap_supervisor.pid")

PROXY_LOG = os.path.join(DESKTOP, "mcap_proxy.out.log")
FRONTEND_LOG = os.path.join(DESKTOP, "mcap_frontend.out.log")
SUPER_LOG = os.path.join(DESKTOP, "mcap_supervisor.out.log")

MAX_RESTART = 10
RESTART_WINDOW = 60  # 秒内重启次数超过上限则放弃


def log(msg):
    line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    try:
        print(line, flush=True)
    except Exception:
        pass
    try:
        with open(SUPER_LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def port_in_use(port):
    """检查本机指定 TCP 端口是否已在监听."""
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(0.4)
    try:
        return s.connect_ex(("127.0.0.1", port)) == 0
    except Exception:
        return False
    finally:
        s.close()


def acquire_lock():
    """单实例锁: 若已有存活的监管进程则退出."""
    if os.path.exists(PIDFILE):
        try:
            with open(PIDFILE, "r") as f:
                old_pid = int(f.read().strip())
            # 检测进程是否存活
            p = subprocess.run(
                ["tasklist", "/FI", f"PID eq {old_pid}"],
                capture_output=True, text=True,
            )
            if str(old_pid) in p.stdout:
                log(f"已有监管进程 PID={old_pid} 在运行, 退出避免重复.")
                sys.exit(0)
        except Exception:
            pass
    with open(PIDFILE, "w") as f:
        f.write(str(os.getpid()))
    return old_pid if False else None


def start_proxy():
    log("代理端口 8080 占用检查: " + ("已占用, 跳过" if port_in_use(8080) else "空闲, 启动"))
    if port_in_use(8080):
        return None
    return subprocess.Popen(
        [PY, PROXY],
        cwd=DESKTOP,
        stdout=open(PROXY_LOG, "w", encoding="utf-8", buffering=1),
        stderr=subprocess.STDOUT,
        creationflags=subprocess.CREATE_NO_WINDOW,  # 同样不创建可见窗口
    )


def start_frontend():
    log("前端端口 3000 占用检查: " + ("已占用, 跳过" if port_in_use(3000) else "空闲, 启动"))
    if port_in_use(3000):
        return None
    env = os.environ.copy()
    env["PATH"] = NODE + ";" + env.get("PATH", "")
    env["WRANGLER_LOG_PATH"] = os.path.join(WEB, ".wrangler", "wrangler.log")
    return subprocess.Popen(
        [NODE_EXE, FRONTEND_CLI, "dev", "--port", "3000"],
        cwd=WEB,
        env=env,
        stdout=open(FRONTEND_LOG, "w", encoding="utf-8", buffering=1),
        stderr=subprocess.STDOUT,
        creationflags=subprocess.CREATE_NO_WINDOW,  # 关键: 不创建可见 console 窗口
    )


def main():
    acquire_lock()
    log(f"supervisor 启动 PID={os.getpid()}")
    children = {"proxy": None, "frontend": None}
    restart_times = {"proxy": [], "frontend": []}
    running = True

    def handle_term(signum, frame):
        nonlocal running
        running = False
        log(f"收到终止信号 {signum}, 正在停止子进程...")
        for name, p in children.items():
            if p and p.poll() is None:
                try:
                    p.terminate()
                except Exception:
                    pass

    signal.signal(signal.SIGTERM, handle_term)

    try:
        while running:
            # 拉起缺失的子进程
            if children["proxy"] is None or (children["proxy"] and children["proxy"].poll() is not None):
                children["proxy"] = start_proxy()
                if children["proxy"]:
                    log(f"代理已启动 PID={children['proxy'].pid}")
            if children["frontend"] is None or (children["frontend"] and children["frontend"].poll() is not None):
                children["frontend"] = start_frontend()
                if children["frontend"]:
                    log(f"前端已启动 PID={children['frontend'].pid}")

            # 等待任一子进程退出
            exited = None
            while running:
                for name, p in children.items():
                    if p is not None and p.poll() is not None:
                        exited = name
                        break
                if exited:
                    break
                time.sleep(1)

            if not running:
                break

            # 某子进程退出了 -> 评估重启
            now = time.time()
            hist = restart_times[exited]
            hist = [t for t in hist if now - t < RESTART_WINDOW]
            hist.append(now)
            restart_times[exited] = hist
            code = children[exited].returncode
            log(f"{exited} 已退出 (code={code}), 近 {RESTART_WINDOW}s 内第 {len(hist)} 次重启")
            if len(hist) > MAX_RESTART:
                log(f"{exited} 重启过于频繁, 放弃. supervisor 退出.")
                running = False
                break
            children[exited] = None
            time.sleep(2)
    finally:
        for name, p in children.items():
            if p and p.poll() is None:
                try:
                    p.terminate()
                except Exception:
                    pass
        try:
            if os.path.exists(PIDFILE):
                os.remove(PIDFILE)
        except Exception:
            pass
        log("supervisor 退出")


if __name__ == "__main__":
    main()
