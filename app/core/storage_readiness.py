"""Bounded, path-redacted checks for production persistent storage."""

import os
import shutil
import sys
import tempfile
import uuid
from pathlib import Path
from typing import Dict

from app.core.config import settings


def _check_directory(name: str, configured_path: str, *, require_write: bool) -> tuple[str, int | None]:
    path = Path(configured_path).expanduser()
    try:
        if not path.is_dir() or not os.access(path, os.R_OK | (os.W_OK if require_write else 0)):
            return "unavailable", None
        free_bytes = shutil.disk_usage(path).free
        if free_bytes < settings.STORAGE_MIN_FREE_BYTES:
            return "insufficient_capacity", free_bytes
        if require_write:
            probe = path / f".axiom-readiness-{uuid.uuid4().hex}.tmp"
            fd = os.open(probe, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            try:
                os.write(fd, b"ok")
                os.fsync(fd)
            finally:
                os.close(fd)
                probe.unlink(missing_ok=True)
        return "ready", free_bytes
    except OSError:
        return "unavailable", None


def check_storage_readiness() -> Dict[str, str]:
    """Check only paths needed by the current production process role."""
    role = settings.AXIOM_PROCESS_ROLE.strip().lower()
    if role == "migration":
        return {"storage": "not_required"}

    paths = {
        "documents": (settings.DOCUMENT_STORAGE_DIR, role == "api" or role == "worker"),
        "artifacts": (settings.ARTIFACT_STORAGE_DIR, role == "worker"),
        "jobs": (settings.RESEARCH_WORKING_DIR, role == "worker"),
        "temporary": (tempfile.gettempdir(), role in {"api", "worker"}),
    }
    result: Dict[str, str] = {}
    for name, (path, require_write) in paths.items():
        state, _free_bytes = _check_directory(name, path, require_write=require_write)
        result[name] = state
    return result


if __name__ == "__main__":
    statuses = check_storage_readiness()
    raise SystemExit(0 if all(value in {"ready", "not_required"} for value in statuses.values()) else 1)
