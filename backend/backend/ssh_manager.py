from __future__ import annotations

import re
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import paramiko


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def group_camera_nodes(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Group V4L2 nodes by physical USB identity and retain capture-capable nodes."""
    groups: dict[str, dict[str, Any]] = {}
    all_nodes = sorted({str(item.get("node") or "") for item in records if item.get("node")})
    for item in records:
        node = str(item.get("node") or "")
        capabilities = str(item.get("capabilities") or "")
        label = " ".join([
            str(item.get("model") or ""), str(item.get("name") or ""), capabilities
        ]).lower()
        capture = (
            ("video capture" in capabilities.lower() or "capture" in capabilities.lower())
            and not any(word in label for word in ("metadata", "meta capture", "isp", "virtual"))
        )
        physical_path = str(item.get("usb_parent") or item.get("id_path") or "")
        physical_path = re.sub(r"/video4linux/video\d+$", "", physical_path)
        physical_path = re.sub(r":\d+\.\d+(?:-video-index\d+)?$", "", physical_path)
        key = str(item.get("serial") or physical_path or node)
        group = groups.setdefault(key, {
            "key": key,
            "model": str(item.get("model") or item.get("name") or "未知摄像头"),
            "serial": str(item.get("serial") or ""),
            "path": physical_path,
            "nodes": [],
            "capture_nodes": [],
        })
        if node:
            group["nodes"].append(node)
            if capture:
                group["capture_nodes"].append(node)
    physical = [
        {**group, "nodes": sorted(set(group["nodes"])),
         "capture_nodes": sorted(set(group["capture_nodes"]))}
        for group in groups.values() if group["capture_nodes"]
    ]
    physical.sort(key=lambda item: item["key"])
    capture_nodes = sorted({node for item in physical for node in item["capture_nodes"]})
    return {
        "physical_devices": physical,
        "physical_count": len(physical),
        "video_nodes": all_nodes,
        "video_node_count": len(all_nodes),
        "capture_nodes": capture_nodes,
        "devices": capture_nodes,
        "status": "connected" if physical else "missing",
    }


@dataclass
class SSHSession:
    id: str
    device: str
    ip: str
    username: str
    port: int
    client: paramiko.SSHClient
    connect_time: str
    lock: threading.Lock


class SSHManager:
    """In-memory SSH sessions. Passwords, private keys and tokens are never persisted."""

    def __init__(self) -> None:
        self._sessions: dict[str, SSHSession] = {}
        self._lock = threading.Lock()

    def connect(self, config: dict[str, Any]) -> dict[str, Any]:
        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        auth = str(config.get("auth_type") or "password")
        kwargs: dict[str, Any] = {
            "hostname": str(config["ip"]).strip(),
            "port": int(config.get("port") or 22),
            "username": str(config["username"]).strip(),
            "timeout": 10,
            "banner_timeout": 10,
            "auth_timeout": 10,
            "look_for_keys": False,
            "allow_agent": False,
        }
        if auth == "key":
            kwargs["key_filename"] = str(config.get("key_path") or "").strip()
            kwargs["passphrase"] = config.get("passphrase") or None
        else:
            kwargs["password"] = config.get("password") or ""
        client.connect(**kwargs)
        session_id = uuid.uuid4().hex
        session = SSHSession(
            id=session_id,
            device=str(config["device"]).strip(),
            ip=kwargs["hostname"],
            username=kwargs["username"],
            port=kwargs["port"],
            client=client,
            connect_time=utc_now(),
            lock=threading.Lock(),
        )
        with self._lock:
            self._sessions[session_id] = session
        return self.public(session)

    def public(self, session: SSHSession) -> dict[str, Any]:
        return {
            "session_id": session.id,
            "device": session.device,
            "ip": session.ip,
            "connect_time": session.connect_time,
            "status": "connected",
        }

    def get(self, session_id: str) -> SSHSession:
        with self._lock:
            session = self._sessions.get(session_id)
        if not session or not session.client.get_transport() or not session.client.get_transport().is_active():
            raise KeyError("SSH session 不存在或已断开")
        return session

    def execute(self, session_id: str, command: str, timeout: int = 15) -> tuple[int, str, str]:
        session = self.get(session_id)
        with session.lock:
            _, stdout, stderr = session.client.exec_command(command, timeout=timeout)
            code = stdout.channel.recv_exit_status()
            return code, stdout.read().decode("utf-8", "replace"), stderr.read().decode("utf-8", "replace")

    def preflight(self, session_id: str, platform_host: str = "") -> dict[str, Any]:
        # Read-only commands only. pgrep intentionally excludes this process itself.
        platform = re.sub(r"[^A-Za-z0-9.:-]", "", platform_host)
        command = r"""
printf '__CAMERAS__\n'
for node in /dev/video*; do
  [ -e "$node" ] || continue
  props="$(udevadm info --query=property --name="$node" 2>/dev/null || true)"
  serial="$(printf '%s\n' "$props" | sed -n 's/^ID_SERIAL_SHORT=//p' | head -1)"
  [ -n "$serial" ] || serial="$(printf '%s\n' "$props" | sed -n 's/^ID_SERIAL=//p' | head -1)"
  id_path="$(printf '%s\n' "$props" | sed -n 's/^ID_PATH=//p' | head -1)"
  model="$(printf '%s\n' "$props" | sed -n 's/^ID_MODEL_FROM_DATABASE=//p' | head -1)"
  [ -n "$model" ] || model="$(printf '%s\n' "$props" | sed -n 's/^ID_MODEL=//p' | head -1)"
  name="$(cat "/sys/class/video4linux/${node##*/}/name" 2>/dev/null || true)"
  usb_parent="$(udevadm info --query=path --name="$node" 2>/dev/null || true)"
  caps="$(v4l2-ctl --device="$node" --all 2>/dev/null || true)"
  caps_line="$(printf '%s\n' "$caps" | grep -E 'Video Capture|Metadata Capture|Device Caps' | tr '\n' ';')"
  printf '%s\t%s\t%s\t%s\t%s\t%s\n' "$node" "$serial" "$id_path" "$usb_parent" "$model|$name" "$caps_line"
done
printf '__RECORDERS__\n'; pgrep -af '(^|/)(stereo_)?recorder([[:space:]]|$)' || true
printf '__CPU__\n'; top -bn1 | head -5
printf '__MEMORY__\n'; free -b
printf '__DISK__\n'; df -Pk
printf '__TEMP__\n'; (vcgencmd measure_temp 2>/dev/null || cat /sys/class/thermal/thermal_zone0/temp 2>/dev/null) || true
printf '__POWER__\n'; vcgencmd get_throttled 2>/dev/null || true
""" + (f"\nprintf '__NETWORK__\\n'; ping -c 1 -W 2 {platform} 2>/dev/null || true" if platform else "")
        _, output, error = self.execute(session_id, command, timeout=20)
        sections: dict[str, list[str]] = {}
        current = "OTHER"
        for line in output.splitlines():
            match = re.fullmatch(r"__([A-Z]+)__", line.strip())
            if match:
                current = match.group(1).lower()
                sections[current] = []
            else:
                sections.setdefault(current, []).append(line)
        camera_records: list[dict[str, Any]] = []
        for line in sections.get("cameras", []):
            parts = line.split("\t")
            if len(parts) < 6 or not parts[0].startswith("/dev/video"):
                continue
            model, _, name = parts[4].partition("|")
            camera_records.append({
                "node": parts[0], "serial": parts[1], "id_path": parts[2],
                "usb_parent": parts[3], "model": model, "name": name,
                "capabilities": parts[5],
            })
        camera = group_camera_nodes(camera_records)
        recorder_lines = [line.strip() for line in sections.get("recorders", []) if line.strip()]
        temp_raw = " ".join(sections.get("temp", []))
        temp_match = re.search(r"(-?\d+(?:\.\d+)?)", temp_raw)
        temperature = float(temp_match.group(1)) if temp_match else None
        if temperature and temperature > 1000:
            temperature /= 1000
        return {
            "checked_at": utc_now(),
            "camera": camera,
            "recorder": {
                "processes": recorder_lines,
                "status": "running" if recorder_lines else "idle",
                "can_start": not recorder_lines,
            },
            "system": {
                "cpu": "\n".join(sections.get("cpu", [])),
                "memory": "\n".join(sections.get("memory", [])),
                "disk": "\n".join(sections.get("disk", [])),
                "temperature": temperature,
                "power": "\n".join(sections.get("power", [])) or "unsupported",
                "network": "\n".join(sections.get("network", [])) or "not_checked",
            },
            "status": "ready" if camera["physical_count"] and not recorder_lines else "blocked" if recorder_lines else "warning",
            "error": error.strip() or None,
        }

    def sftp_get(self, session_id: str, remote_path: str, local_path: str, callback=None) -> None:
        session = self.get(session_id)
        with session.lock:
            sftp = session.client.open_sftp()
            try:
                sftp.get(remote_path, local_path, callback=callback)
            finally:
                sftp.close()

    def close(self, session_id: str) -> None:
        with self._lock:
            session = self._sessions.pop(session_id, None)
        if session:
            session.client.close()
