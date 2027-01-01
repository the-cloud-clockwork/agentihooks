from __future__ import annotations

import json
import time
from pathlib import Path

from hooks import config

API_DOWN = "api-down"
START_LATE = "start-late"


def marker_path(name: str = API_DOWN) -> Path:
    return config.AGENTIHOOKS_HOME / "classifier" / name


def is_down(ttl_s: float, name: str = API_DOWN) -> bool:
    try:
        marked = marker_path(name).stat().st_mtime
    except FileNotFoundError:
        return False
    return time.time() - marked < ttl_s


def mark_down(failures: list[dict[str, str]] | None = None, name: str = API_DOWN) -> None:
    path = marker_path(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(failures or []))


def failures(name: str = API_DOWN) -> list[dict[str, str]]:
    try:
        return json.loads(marker_path(name).read_text())
    except (OSError, ValueError):
        return []


def clear() -> None:
    marker_path().unlink(missing_ok=True)
