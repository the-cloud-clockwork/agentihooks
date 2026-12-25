"""What one hook process keeps for the next one of its session, in a file.

Each state is one JSON object under the agentihooks home, named by its kind and session. It ends a set time after its
last write. A disk that refuses it costs the state and never the hook.
"""

import contextlib
import hashlib
import json
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

from hooks import config
from hooks.common import log  # pyright: ignore[reportUnknownVariableType]
from hooks.compat import fcntl

FOLDER = "hook-state"


def _folder(kind: str) -> Path:
    return config.AGENTIHOOKS_HOME / FOLDER / kind


def _path(kind: str, session_id: str) -> Path:
    return _folder(kind) / f"{hashlib.sha256(session_id.encode()).hexdigest()}.json"


def _ended(path: Path, ttl: float) -> bool:
    return time.time() - path.stat().st_mtime >= ttl


def live(flag: Path, ttl: float) -> bool:
    """Whether a flag file is there and was written less than ttl seconds ago."""
    try:
        return not _ended(flag, ttl)
    except OSError:
        return False


def read(kind: str, session_id: str, ttl: float) -> dict[str, Any]:
    """The kept state, empty when there is none, it ended or it cannot be read."""
    path = _path(kind, session_id)
    try:
        if _ended(path, ttl):
            return {}
        found: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return cast("dict[str, Any]", found) if isinstance(found, dict) else {}


def update(kind: str, session_id: str, ttl: float, change: Callable[[dict[str, Any]], None]) -> None:
    """Apply change to the kept state and write it back, one process at a time, dropping the states that ended."""
    path = _path(kind, session_id)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with (path.parent / "lock").open("a+") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            state = read(kind, session_id, ttl)
            change(state)
            temporary = path.with_suffix(f".{os.getpid()}.tmp")
            temporary.write_text(json.dumps(state), encoding="utf-8")
            temporary.replace(path)
            _prune(path.parent, ttl)
    except OSError as error:
        log("state_file: write failed", {"kind": kind, "error": str(error)})


def drop(kind: str, session_id: str) -> None:
    """Remove the kept state."""
    with contextlib.suppress(OSError):
        _path(kind, session_id).unlink(missing_ok=True)


def _prune(folder: Path, ttl: float) -> None:
    for kept in folder.glob("*.*"):
        with contextlib.suppress(OSError):
            if _ended(kept, ttl):
                kept.unlink()
