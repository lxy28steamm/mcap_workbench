from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable


class QualityAnalyzer:
    """Adds file-integrity evidence and merges it with the platform's existing analysis."""

    def __init__(self, existing_analyzer: Callable[[str, list[str], int, int], dict[str, dict[str, Any]]]) -> None:
        self.existing_analyzer = existing_analyzer

    @staticmethod
    def sha256(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as source:
            for chunk in iter(lambda: source.read(8 * 1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    def analyze(self, job_id: str, file_path: Path) -> dict[str, Any]:
        analyses = self.existing_analyzer(job_id, [str(file_path)], 5, 98)
        existing = analyses.get(file_path.name, {})
        stat = file_path.stat()
        integrity = {
            "status": "PASS" if stat.st_size > 0 else "FAIL",
            "file_size": stat.st_size,
            "sha256": self.sha256(file_path),
            "created_at": datetime.fromtimestamp(stat.st_ctime, timezone.utc).isoformat(),
            "modified_at": datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(),
        }
        existing["integrity"] = integrity
        existing["source_type"] = "remote_recording"
        existing["status"] = "FAIL" if integrity["status"] == "FAIL" or existing.get("status") == "FAIL" else existing.get("status", "CHECK")
        return existing
