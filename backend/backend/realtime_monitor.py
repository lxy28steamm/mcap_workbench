from __future__ import annotations

import re
import shlex
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


class RealtimeMonitor:
    def __init__(self, execute: Callable[[str, str, int], tuple[int, str, str]], interval: int = 60) -> None:
        self.execute = execute
        self.interval = max(5, interval)
        self._stops: dict[str, threading.Event] = {}

    def start(self, task_id: str, session_id: str, remote_file: str, sink: Callable[[dict[str, Any]], None]) -> None:
        stop = threading.Event()
        self._stops[task_id] = stop

        def run() -> None:
            previous_size = 0
            previous_time = time.monotonic()
            while not stop.is_set():
                quoted_file = shlex.quote(remote_file)
                quoted_dir = shlex.quote(remote_file.rsplit("/", 1)[0] or ".")
                command = (
                    f"stat -c '%s %Y' -- {quoted_file} 2>/dev/null; "
                    "top -bn1 | grep -E 'Cpu\\(s\\)|%Cpu' | head -1; "
                    "free -b | awk '/Mem:/{print $2,$3}'; "
                    "cat /sys/class/thermal/thermal_zone0/temp 2>/dev/null || true; "
                    f"df -Pk --output=avail {quoted_dir} 2>/dev/null | tail -1"
                )
                _, stdout, _ = self.execute(session_id, command, 15)
                lines = [line.strip() for line in stdout.splitlines() if line.strip()]
                size_match = re.match(r"(\d+)\s+(\d+)", lines[0]) if lines else None
                size = int(size_match.group(1)) if size_match else previous_size
                moment = time.monotonic()
                elapsed = max(0.001, moment - previous_time)
                write_mbps = max(0.0, size - previous_size) / elapsed / 1024 / 1024
                temp = next((float(line) / 1000 for line in lines if line.isdigit() and float(line) > 1000), None)
                sink({
                    "timestamp": now(),
                    "file_size": size,
                    "disk_write_mbps": round(write_mbps, 2),
                    "temperature": temp,
                    "raw": lines[1:],
                    "rgb": {"status": "collecting"},
                    "depth": {"status": "collecting"},
                    "imu": {"status": "collecting"},
                })
                previous_size, previous_time = size, moment
                stop.wait(self.interval)

        threading.Thread(target=run, name=f"monitor-{task_id}", daemon=True).start()

    def stop(self, task_id: str) -> None:
        event = self._stops.pop(task_id, None)
        if event:
            event.set()
