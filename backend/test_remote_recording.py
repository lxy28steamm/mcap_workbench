from __future__ import annotations

import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend.recorder_manager import RecorderManager
from backend.ssh_manager import group_camera_nodes


class FakeMonitor:
    def __init__(self) -> None:
        self.stopped: list[str] = []

    def stop(self, task_id: str) -> None:
        self.stopped.append(task_id)


class FakeSSH:
    def __init__(self, writable: bool = True, target_exists: bool = False) -> None:
        self.writable = writable
        self.target_exists = target_exists
        self.session = SimpleNamespace(device="camera-1", ip="127.0.0.1", username="tester")

    def get(self, _session_id: str):
        return self.session

    def preflight(self, _session_id: str, _host: str = ""):
        return {
            "status": "ready",
            "recorder": {"can_start": True, "status": "idle", "processes": []},
            "camera": {"physical_count": 1, "devices": ["/dev/video19"]},
        }

    def execute(self, _session_id: str, command: str, _timeout: int = 15):
        if command.startswith("findmnt"):
            return 1, "", ""
        if command.startswith("ls -ld"):
            return (0, "drwxr-xr-x tester tester records", "") if self.writable else (2, "", "No such file")
        if command.startswith("df -Pk"):
            return 0, "Filesystem 1024-blocks Used Available Capacity Mounted on\n/dev/x 1000000 1 999999 1% /\n", ""
        if command.startswith("df -h"):
            return 0, "Filesystem Size Used Avail Use% Mounted on\n/dev/x 1G 1M 999M 1% /\n", ""
        if command.startswith("test -d") or command.startswith("test -w"):
            return (0, "", "") if self.writable else (1, "", "permission denied")
        if command.startswith("test ! -e"):
            return (1, "", "target exists") if self.target_exists else (0, "", "")
        return 0, "", ""


def manager_at(root: Path, ssh: FakeSSH) -> RecorderManager:
    manager = object.__new__(RecorderManager)
    manager.root = root / "recordings"
    manager.root.mkdir(parents=True)
    manager.ssh = ssh
    manager.monitor = FakeMonitor()
    manager.analyzer = None
    manager.importer = None
    manager.conclusion_sink = None
    manager.uploader = None
    manager._threads = {}
    manager._locks = {}
    return manager


class RemoteRecordingTests(unittest.TestCase):
    def test_multiple_nodes_from_one_usb_camera_count_as_one(self):
        records = []
        for index in range(17):
            records.append({
                "node": f"/dev/video{19 + index}",
                "serial": "SERIAL-ONE",
                "id_path": f"pci-usb-0:1.2:1.{index}-video-index{index}",
                "usb_parent": f"/devices/usb1/1-2/1-2:1.{index}/video4linux/video{19 + index}",
                "model": "Stereo Camera",
                "name": "Metadata" if index > 1 else "RGB",
                "capabilities": "Metadata Capture" if index > 1 else "Video Capture",
            })
        result = group_camera_nodes(records)
        self.assertEqual(result["physical_count"], 1)
        self.assertEqual(result["video_node_count"], 17)
        self.assertEqual(result["capture_nodes"], ["/dev/video19", "/dev/video20"])

    def test_unwritable_directory_never_creates_recording_task(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = manager_at(Path(tmp), FakeSSH(writable=False))
            with self.assertRaisesRegex(RuntimeError, "录制启动失败"):
                manager.start({
                    "session_id": "s", "output_path": "/home/tester/records",
                    "duration": 20, "recorder_command": "./stereo_recorder",
                })
            self.assertEqual(manager.list(), [])

    def test_failure_atomically_clears_recording_and_sensor_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = manager_at(Path(tmp), FakeSSH())
            task_id = "REC_20260730_ABCDEF"
            manager.write({
                "id": task_id, "status": "recording", "recording": True,
                "monitor": {"rgb": {"status": "collecting"}},
                "sensor_state": {"rgb": "collecting", "depth": "collecting", "imu": "collecting"},
            })
            failed = manager._fail_task(task_id, "boom")
            self.assertEqual(failed["status"], "failed")
            self.assertFalse(failed["recording"])
            self.assertIsNone(failed["monitor"])
            self.assertEqual(failed["quality_status"], "failed")
            self.assertEqual(set(failed["sensor_state"].values()), {"idle"})
            self.assertIn(task_id, manager.monitor.stopped)

    def test_filename_is_task_id_and_repeated_tasks_do_not_collide(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = manager_at(Path(tmp), FakeSSH())
            request = {
                "session_id": "s", "output_path": "/home/tester/records",
                "duration": 20, "task_name": "11",
                "recorder_command": "./stereo_recorder",
            }
            with patch.object(threading.Thread, "start", return_value=None):
                first = manager.start(request)
                second = manager.start(request)
            self.assertEqual(Path(first["file_path"]).stem, first["id"])
            self.assertEqual(Path(second["file_path"]).stem, second["id"])
            self.assertNotEqual(first["file_path"], second["file_path"])
            self.assertNotEqual(first["id"], second["id"])

    def test_existing_target_is_never_overwritten(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = manager_at(Path(tmp), FakeSSH(target_exists=True))
            with self.assertRaisesRegex(RuntimeError, "禁止覆盖"):
                manager.start({
                    "session_id": "s", "output_path": "/home/tester/records",
                    "duration": 20, "recorder_command": "./stereo_recorder",
                })
            self.assertEqual(manager.list(), [])


if __name__ == "__main__":
    unittest.main()
