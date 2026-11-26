from __future__ import annotations

import json
import os
import re
import shlex
import signal
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .quality_analyzer import QualityAnalyzer
from .realtime_monitor import RealtimeMonitor
from .ssh_manager import SSHManager
from .upload_manager import UploadManager


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def safe_replace(tmp: Path, target: Path, attempts: int = 10) -> None:
    """Windows 安全原子替换：清只读位 + 退避重试，规避 OneDrive/Defender 文件锁 (WinError 5)。"""
    last_exc: Exception | None = None
    for i in range(attempts):
        try:
            if target.exists():
                try:
                    os.chmod(target, 0o666)
                except OSError:
                    pass
            tmp.replace(target)
            return
        except PermissionError as exc:
            last_exc = exc
            time.sleep(0.2 * (i + 1))
    if last_exc is not None:
        raise last_exc


class RecorderManager:
    def __init__(self, data_dir: Path, ssh: SSHManager, analyzer: QualityAnalyzer, importer: Callable[[dict[str, Any], Path, dict[str, Any]], str], conclusion_sink: Callable[[str, Path, dict[str, Any]], None]) -> None:
        self.root = data_dir / "recordings"
        self.root.mkdir(parents=True, exist_ok=True)
        self.ssh, self.analyzer, self.importer, self.conclusion_sink = ssh, analyzer, importer, conclusion_sink
        self.monitor = RealtimeMonitor(ssh.execute)
        self.uploader = UploadManager()
        self._threads: dict[str, threading.Thread] = {}
        self._locks: dict[str, threading.Lock] = {}

    def _path(self, task_id: str) -> Path:
        if not re.fullmatch(r"REC_\d{8}_[A-F0-9]{6}", task_id):
            raise KeyError("录制任务不存在")
        return self.root / task_id / "task.json"

    def read(self, task_id: str) -> dict[str, Any]:
        path = self._path(task_id)
        if not path.is_file():
            raise KeyError("录制任务不存在")
        return json.loads(path.read_text("utf-8"))

    def write(self, data: dict[str, Any]) -> None:
        path = self._path(data["id"])
        path.parent.mkdir(parents=True, exist_ok=True)
        data["updated_at"] = now()
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", "utf-8")
        safe_replace(temporary, path)

    def update(self, task_id: str, **changes: Any) -> dict[str, Any]:
        lock = self._locks.setdefault(task_id, threading.Lock())
        with lock:
            data = self.read(task_id)
            data.update(changes)
            self.write(data)
            return data

    def list(self) -> list[dict[str, Any]]:
        tasks = []
        for path in self.root.glob("*/task.json"):
            try:
                tasks.append(json.loads(path.read_text("utf-8")))
            except (OSError, json.JSONDecodeError):
                pass
        return sorted(tasks, key=lambda item: item.get("created_at", ""), reverse=True)

    def start(self, request: dict[str, Any]) -> dict[str, Any]:
        session_id = str(request["session_id"])
        session = self.ssh.get(session_id)
        preflight = self.ssh.preflight(session_id, str(request.get("platform_host") or ""))
        if not preflight["recorder"]["can_start"]:
            raise RuntimeError("设备已有 recorder 任务运行，禁止启动新任务")
        duration = max(1, min(86400, int(request.get("duration") or 300)))
        task_id = f"REC_{datetime.now().strftime('%Y%m%d')}_{uuid.uuid4().hex[:6].upper()}"
        safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", str(request.get("task_name") or task_id))
        output_dir = str(
            request.get("output_path") or "/home/ls/mcap-agent/web_data/records"
        ).rstrip("/")
        if not output_dir.startswith("/"):
            raise ValueError("录制目录必须为绝对路径")
        remote_file = f"{output_dir}/{task_id}.mcap"
        recorder = str(request.get("recorder_command") or "./stereo_recorder").strip()
        if not re.fullmatch(r"[A-Za-z0-9_./-]+", recorder):
            raise ValueError("录制命令格式无效")
        command = f"{shlex.quote(recorder)} --duration {duration} --output {shlex.quote(remote_file)}"
        directory_check = self._precheck_recording_directory(
            session_id, task_id, output_dir, remote_file, command, duration
        )
        data = {
            "id": task_id, "device": session.device, "ip": session.ip,
            "task_name": safe_name, "created_at": now(), "start_time": None,
            "end_time": None, "duration": duration, "status": "prechecking",
            "progress": 0, "file_path": remote_file, "expected_file_path": remote_file,
            "actual_file_path": None, "pid": None, "recording_command": command,
            "recorder_stdout": "", "recorder_stderr": "", "remote_directory_listing": [],
            "monitor": None, "recording": False,
            "sensor_state": {"rgb": "idle", "depth": "idle", "imu": "idle"},
            "quality_status": "idle", "preflight": preflight,
            "directory_check": directory_check, "quality_report": None,
            "existing_job_id": None, "upload": None, "message": "准备远程录制",
        }
        self.write(data)
        # Upload credentials are passed only to this worker closure and never written.
        upload_config = {
            "url": str(request.get("platform_url") or ""),
            "token": str(request.get("token") or ""),
        }
        thread = threading.Thread(target=self._run, args=(task_id, session_id, command, upload_config), name=f"record-{task_id}", daemon=True)
        self._threads[task_id] = thread
        thread.start()
        return data

    def _precheck_recording_directory(
        self,
        session_id: str,
        task_id: str,
        output_dir: str,
        remote_file: str,
        command: str,
        duration: int,
    ) -> dict[str, Any]:
        quoted_dir = shlex.quote(output_dir)
        quoted_file = shlex.quote(remote_file)
        session = self.ssh.get(session_id)
        findmnt_code, findmnt_out, findmnt_err = self.ssh.execute(
            session_id, "findmnt -n /data 2>&1", 10
        )
        _, ls_out, ls_err = self.ssh.execute(
            session_id, f"ls -ld -- {quoted_dir} 2>&1", 10
        )
        df_code, df_out, df_err = self.ssh.execute(
            session_id, f"df -Pk -- {quoted_dir} 2>&1", 10
        )
        _, df_h_out, df_h_err = self.ssh.execute(
            session_id, f"df -h -- {quoted_dir} 2>&1", 10
        )
        exists_code, _, exists_err = self.ssh.execute(
            session_id, f"test -d {quoted_dir}", 10
        )
        writable_code, _, writable_err = self.ssh.execute(
            session_id, f"test -w {quoted_dir}", 10
        )
        target_code, _, target_err = self.ssh.execute(
            session_id, f"test ! -e {quoted_file}", 10
        )
        required_kb = max(256 * 1024, duration * 5 * 1024)
        available_kb = 0
        if df_code == 0:
            lines = [line for line in df_out.splitlines() if line.strip()]
            if len(lines) >= 2:
                try:
                    available_kb = int(lines[-1].split()[3])
                except (ValueError, IndexError):
                    pass
        details = {
            "task_id": task_id, "ssh_user": session.username,
            "recording_command": command, "remote_directory": output_dir,
            "stdout": "", "stderr": "\n".join(filter(None, [
                findmnt_err.strip(), ls_err.strip(), df_err.strip(), df_h_err.strip(),
                exists_err.strip(), writable_err.strip(), target_err.strip(),
            ])),
            "exit_code": max(findmnt_code if output_dir == "/data" or output_dir.startswith("/data/") else 0,
                             exists_code, writable_code, df_code, target_code),
            "findmnt": findmnt_out.strip(), "ls_ld": ls_out.strip(),
            "df_h": df_h_out.strip(), "available_kb": available_kb,
            "required_kb": required_kb,
        }
        reason = ""
        if (output_dir == "/data" or output_dir.startswith("/data/")) and findmnt_code != 0:
            reason = "数据盘未挂载"
        elif exists_code != 0 or writable_code != 0:
            reason = f"录制启动失败：远程目录 {output_dir} 不存在或当前用户无写权限。"
        elif target_code != 0:
            reason = f"目标 MCAP 文件已存在，禁止覆盖：{remote_file}"
        elif df_code != 0:
            reason = "无法检查录制目录剩余磁盘空间"
        elif available_kb < required_kb:
            reason = f"录制目录剩余空间不足：需要至少 {required_kb} KB，可用 {available_kb} KB"
        if reason:
            detail_text = "\n".join([
                reason, "详细信息：", f"任务 ID：{task_id}",
                f"SSH 用户：{session.username}", f"录制命令：{command}",
                f"远程目录：{output_dir}", "stdout：<empty>",
                f"stderr：{details['stderr'] or '<empty>'}",
                f"exit code：{details['exit_code']}",
                f"findmnt 结果：{details['findmnt'] or '<empty>'}",
                f"ls -ld 结果：{details['ls_ld'] or '<empty>'}",
                f"df -h 结果：{details['df_h'] or '<empty>'}",
            ])
            raise RuntimeError(detail_text)
        return details

    def _fail_task(self, task_id: str, message: str, **diagnostics: Any) -> dict[str, Any]:
        self.monitor.stop(task_id)
        return self.update(
            task_id, status="failed", end_time=now(), recording=False,
            pid=None, monitor=None,
            sensor_state={"rgb": "idle", "depth": "idle", "imu": "idle"},
            quality_status="failed", message=message, **diagnostics,
        )

    def _remote_mcap_files(self, session_id: str, output_dir: str) -> list[dict[str, Any]]:
        quoted_dir = shlex.quote(output_dir)
        command = (
            f"find {quoted_dir} -maxdepth 1 -type f -name '*.mcap' "
            r"-printf '%p\t%s\t%T@\n' 2>/dev/null | sort"
        )
        code, stdout, stderr = self.ssh.execute(session_id, command, 10)
        if code:
            raise RuntimeError(f"远程目录文件列表读取失败：{stderr.strip() or stdout.strip()}")
        files: list[dict[str, Any]] = []
        for line in stdout.splitlines():
            parts = line.rsplit("\t", 2)
            if len(parts) != 3:
                continue
            try:
                files.append({"path": parts[0], "size": int(parts[1]), "mtime": float(parts[2])})
            except ValueError:
                continue
        return files

    @staticmethod
    def _stdout_mcap_paths(stdout: str, output_dir: str) -> list[str]:
        # Recorder output is only a hint. Every selected path is subsequently
        # verified with test -s and stat before it is trusted.
        paths = re.findall(r"(?:^|[\s\"'=])(/[^\s\"']+\.mcap)(?=$|[\s\"'])", stdout)
        return [path for path in paths if path == output_dir or path.startswith(output_dir.rstrip("/") + "/")]

    def _identify_remote_file(
        self,
        before: list[dict[str, Any]],
        after: list[dict[str, Any]],
        stdout: str,
        output_dir: str,
        expected: str,
    ) -> str | None:
        before_by_path = {item["path"]: item for item in before}
        changed = [
            item for item in after
            if item["path"] not in before_by_path
            or item["size"] != before_by_path[item["path"]]["size"]
            or item["mtime"] > before_by_path[item["path"]]["mtime"]
        ]
        changed_by_path = {item["path"]: item for item in changed}
        for path in reversed(self._stdout_mcap_paths(stdout, output_dir)):
            if path in changed_by_path:
                return path
        if expected in changed_by_path:
            return expected
        if changed:
            return max(changed, key=lambda item: (item["mtime"], item["size"]))["path"]
        return None

    def _wait_for_remote_file(
        self,
        session_id: str,
        before: list[dict[str, Any]],
        stdout: str,
        output_dir: str,
        expected: str,
    ) -> tuple[str, int, int, list[dict[str, Any]]]:
        stable_count = 0
        last_size: int | None = None
        last_stat: tuple[int, int] | None = None
        remote_file: str | None = None
        listing: list[dict[str, Any]] = []
        for _ in range(30):
            listing = self._remote_mcap_files(session_id, output_dir)
            remote_file = remote_file or self._identify_remote_file(
                before, listing, stdout, output_dir, expected
            )
            if remote_file:
                quoted = shlex.quote(remote_file)
                code, stat_stdout, _ = self.ssh.execute(
                    session_id,
                    f'test -s {quoted} && stat -c "%s %Y" {quoted}',
                    10,
                )
                if code == 0:
                    try:
                        size_text, mtime_text = stat_stdout.strip().split()[-2:]
                        current = (int(size_text), int(mtime_text))
                    except (ValueError, IndexError):
                        current = None
                    if current and current[0] > 0:
                        stable_count = stable_count + 1 if current[0] == last_size else 1
                        last_size = current[0]
                        last_stat = current
                        if stable_count >= 3:
                            return remote_file, current[0], current[1], listing
            time.sleep(1)
        if last_stat:
            raise RuntimeError(
                f"远程文件仍在写入：{remote_file}，最后大小 {last_stat[0]} bytes，"
                "30 秒内未连续 3 次保持稳定"
            )
        raise FileNotFoundError(f"远程文件未生成：{expected}")

    @staticmethod
    def _diagnostic(
        task: dict[str, Any],
        command: str,
        stdout: str,
        stderr: str,
        listing: list[dict[str, Any]],
        missing_path: str,
    ) -> str:
        return (
            f"缺失路径：{missing_path}\n"
            f"任务 ID：{task['id']}\n"
            f"录制命令：{command}\n"
            f"stdout：{stdout or '<empty>'}\n"
            f"stderr：{stderr or '<empty>'}\n"
            f"远程目录文件列表：{json.dumps(listing, ensure_ascii=False)}"
        )

    def _run(self, task_id: str, session_id: str, command: str, upload_config: dict[str, str]) -> None:
        task = self.read(task_id)
        stdout = ""
        stderr = ""
        remote_listing: list[dict[str, Any]] = []
        try:
            expected_file = task["expected_file_path"]
            output_dir = str(Path(expected_file).parent)
            self.update(task_id, status="starting", message="正在启动远程录制")
            quoted_dir = shlex.quote(output_dir)
            quoted_expected = shlex.quote(expected_file)
            code, _, verify_stderr = self.ssh.execute(
                session_id,
                f"test -d {quoted_dir} && test -w {quoted_dir} && test ! -e {quoted_expected}",
                10,
            )
            if code:
                raise RuntimeError(
                    f"录制启动失败：远程目录 {output_dir} 不存在或当前用户无写权限，"
                    f"或者目标文件已存在；stderr={verify_stderr.strip() or '<empty>'}"
                )
            before = self._remote_mcap_files(session_id, output_dir)
            log_path = f"/tmp/{task_id}.log"
            error_path = f"/tmp/{task_id}.stderr"
            exit_path = f"/tmp/{task_id}.exit"
            wrapper = (
                f"{command} >{shlex.quote(log_path)} 2>{shlex.quote(error_path)}; "
                f"status=$?; printf '%s\\n' \"$status\" >{shlex.quote(exit_path)}; exit \"$status\""
            )
            launch = (
                f"rm -f {shlex.quote(log_path)} {shlex.quote(error_path)} {shlex.quote(exit_path)}; "
                f"nohup sh -c {shlex.quote(wrapper)} </dev/null >/dev/null 2>&1 & echo $!"
            )
            code, launch_stdout, launch_stderr = self.ssh.execute(session_id, launch, 15)
            stdout, stderr = launch_stdout, launch_stderr
            if code or not launch_stdout.strip() or not launch_stdout.strip().splitlines()[-1].isdigit():
                raise RuntimeError(
                    f"录制命令启动失败：{launch_stderr.strip() or '无法获取 recorder PID'}"
                )
            pid = int(launch_stdout.strip().splitlines()[-1])
            self.update(
                task_id, status="recording", start_time=now(), pid=pid,
                recording=True,
                sensor_state={"rgb": "collecting", "depth": "collecting", "imu": "collecting"},
                quality_status="recording", message="远程录制中",
            )
            self.monitor.start(task_id, session_id, expected_file, lambda sample: self._monitor(task_id, sample))
            start = time.monotonic()
            while True:
                code, _, _ = self.ssh.execute(session_id, f"kill -0 {pid} 2>/dev/null", 5)
                elapsed = time.monotonic() - start
                self.update(task_id, progress=min(99, round(elapsed / task["duration"] * 100)))
                if code != 0:
                    break
                time.sleep(2)
            self.monitor.stop(task_id)
            self.update(
                task_id, status="finalizing", recording=False, monitor=None,
                sensor_state={"rgb": "idle", "depth": "idle", "imu": "idle"},
                quality_status="finalizing", message="正在完成远程文件写入",
            )
            _, stdout, _ = self.ssh.execute(session_id, f"cat {shlex.quote(log_path)} 2>/dev/null || true", 10)
            _, stderr, _ = self.ssh.execute(session_id, f"cat {shlex.quote(error_path)} 2>/dev/null || true", 10)
            code, exit_stdout, _ = self.ssh.execute(session_id, f"cat {shlex.quote(exit_path)} 2>/dev/null", 10)
            if code or not exit_stdout.strip().isdigit():
                raise RuntimeError(
                    f"录制进程异常退出：无法读取退出状态；stdout={stdout or '<empty>'}；"
                    f"stderr={stderr or '<empty>'}"
                )
            exit_code = int(exit_stdout.strip())
            if exit_code != 0:
                raise RuntimeError(
                    f"录制进程异常退出：exit_code={exit_code}；stdout={stdout or '<empty>'}；"
                    f"stderr={stderr or '<empty>'}"
                )
            try:
                remote_file, remote_size, remote_mtime, remote_listing = self._wait_for_remote_file(
                    session_id, before, stdout, output_dir, expected_file
                )
            except FileNotFoundError as exc:
                remote_listing = self._remote_mcap_files(session_id, output_dir)
                raise FileNotFoundError(
                    "远程文件未生成\n"
                    + self._diagnostic(task, command, stdout, stderr, remote_listing, expected_file)
                ) from exc
            filename_note = ""
            if remote_file != expected_file:
                filename_note = f"实际文件名与预期不同：预期 {expected_file}，实际 {remote_file}；"
            self.update(
                task_id, status="finalizing", progress=99, file_path=remote_file,
                actual_file_path=remote_file, recorder_stdout=stdout, recorder_stderr=stderr,
                remote_directory_listing=remote_listing,
                message=f"{filename_note}远程文件写入已完成，准备下载",
            )
            task_dir = self._path(task_id).parent
            task_dir.mkdir(parents=True, exist_ok=True)
            local = task_dir / Path(remote_file).name
            try:
                self.ssh.sftp_get(session_id, remote_file, str(local))
            except Exception as exc:
                raise RuntimeError(f"SCP 下载失败：{remote_file} -> {local}：{type(exc).__name__}: {exc}") from exc
            if not local.is_file():
                raise FileNotFoundError(
                    "本地文件路径不存在："
                    + self._diagnostic(task, command, stdout, stderr, remote_listing, str(local))
                )
            local_size = local.stat().st_size
            if local_size <= 0 or local_size != remote_size:
                raise RuntimeError(
                    f"SCP 下载失败：文件大小校验不一致；remote={remote_size} bytes，"
                    f"local={local_size} bytes，path={local}"
                )
            downloaded_task = self.update(
                task_id, message=f"{filename_note}下载完成，正在分析",
                remote_file_size=remote_size, remote_file_mtime=remote_mtime,
                local_file_path=str(local), local_file_size=local_size,
            )
            try:
                job_id = self.importer(downloaded_task, local, {})
                report = self.analyzer.analyze(job_id, local)
            except Exception as exc:
                raise RuntimeError(f"MCAP 分析失败：{type(exc).__name__}: {exc}") from exc
            self.conclusion_sink(job_id, local, report)
            quality_path = task_dir / "quality_report.json"
            quality_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", "utf-8")
            manifest_path = task_dir / "manifest.json"
            manifest_path.write_text(json.dumps({
                "task_id": task_id, "device": task.get("device"), "file": local.name,
                "sha256": report.get("integrity", {}).get("sha256"), "quality_status": report.get("status"),
            }, ensure_ascii=False, indent=2) + "\n", "utf-8")
            upload_result = None
            message = "录制与质量分析完成"
            if upload_config["url"] and upload_config["token"]:
                self.update(task_id, status="finalizing", message="分析完成，正在断点续传到管理平台")
                try:
                    upload_result = self.uploader.upload(
                        upload_config["url"], upload_config["token"], task_id,
                        [local, manifest_path, quality_path],
                    )
                    message += "，平台上传成功"
                except Exception as exc:
                    upload_result = {"status": "failed", "error": f"{type(exc).__name__}: {exc}"}
                    message += "，平台上传失败，可稍后重试"
            self.update(
                task_id, status="completed", progress=100, end_time=now(),
                recording=False, monitor=None,
                sensor_state={"rgb": "idle", "depth": "idle", "imu": "idle"},
                quality_status=str(report.get("status") or "completed").lower(),
                quality_report=report, existing_job_id=job_id,
                upload=upload_result, message=message,
            )
        except Exception as exc:
            self.monitor.stop(task_id)
            latest = self.read(task_id)
            missing_path = str(latest.get("actual_file_path") or latest.get("expected_file_path") or latest.get("file_path") or "")
            if isinstance(exc, FileNotFoundError) and "任务 ID：" not in str(exc):
                detail = self._diagnostic(latest, command, stdout, stderr, remote_listing, missing_path)
                message = f"FileNotFoundError: {exc}\n{detail}"
            else:
                message = f"{type(exc).__name__}: {exc}"
            self._fail_task(
                task_id, message,
                recorder_stdout=stdout, recorder_stderr=stderr,
                remote_directory_listing=remote_listing,
            )

    def _monitor(self, task_id: str, sample: dict[str, Any]) -> None:
        try:
            task = self.read(task_id)
            if task.get("status") == "recording" and task.get("recording"):
                self.update(task_id, monitor=sample)
        except KeyError:
            pass

    def stop(self, task_id: str, session_id: str) -> dict[str, Any]:
        task = self.read(task_id)
        if task.get("status") != "recording" or not task.get("pid"):
            raise RuntimeError("任务当前不可停止")
        self.ssh.execute(session_id, f"kill -{signal.SIGINT} {int(task['pid'])}", 5)
        return self.update(task_id, status="stopping", message="正在安全停止 recorder")
