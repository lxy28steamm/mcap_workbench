from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any


class UploadManager:
    """Chunked resumable uploader. Tokens remain in the executing thread only."""

    def upload(self, base_url: str, token: str, task_id: str, files: list[Path], retries: int = 3) -> dict[str, Any]:
        base = base_url.rstrip("/")
        uploaded: list[str] = []
        for path in files:
            if not path.is_file():
                continue
            offset = 0
            for attempt in range(retries):
                try:
                    with path.open("rb") as source:
                        source.seek(offset)
                        while chunk := source.read(8 * 1024 * 1024):
                            request = urllib.request.Request(
                                f"{base}/api/uploads/{task_id}/{path.name}",
                                data=chunk,
                                method="PUT",
                                headers={
                                    "Authorization": f"Bearer {token}",
                                    "Content-Type": "application/octet-stream",
                                    "Upload-Offset": str(offset),
                                },
                            )
                            with urllib.request.urlopen(request, timeout=60) as response:
                                payload = json.loads(response.read() or b"{}")
                                offset = int(payload.get("offset", offset + len(chunk)))
                    uploaded.append(path.name)
                    break
                except (OSError, urllib.error.URLError):
                    if attempt + 1 >= retries:
                        raise
                    time.sleep(2 ** attempt)
        return {"task_id": task_id, "files": uploaded, "status": "success"}
