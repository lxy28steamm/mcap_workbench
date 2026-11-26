"""Remote device services and compatibility entrypoint for ``uvicorn backend:app``.

The legacy project uses backend.py while the requested modules live in backend/.
Python resolves this package first, so load the legacy module under a private name
and re-export its FastAPI application without changing any existing start script.
"""

import importlib.util
from pathlib import Path

_legacy_path = Path(__file__).resolve().parent.parent / "backend.py"
_spec = importlib.util.spec_from_file_location("_mcap_backend_app", _legacy_path)
if _spec is None or _spec.loader is None:
    raise RuntimeError(f"无法加载 Agent 入口：{_legacy_path}")
_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_module)
app = _module.app
