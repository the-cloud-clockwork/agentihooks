import json
import os
import time
from collections.abc import Mapping
from pathlib import Path
from typing import cast

from hooks.config import AGENTIHOOKS_HOME
from scripts.aicode_tokens import atomic_write

WINDOW_VARIABLE = "CLAUDE_CODE_AUTO_COMPACT_WINDOW"


def _snapshot_path(session_id: str) -> Path:
    safe_id = "".join(character if character.isalnum() or character in "-_" else "_" for character in session_id)
    return AGENTIHOOKS_HOME / "context_usage" / f"{safe_id}.json"


def context_tokens(context_window: Mapping[str, object]) -> int:
    usage = context_window.get("current_usage")
    if not isinstance(usage, dict):
        return 0
    counts = cast(dict[str, object], usage)
    parts = [counts.get(part) for part in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")]
    return int(sum(part for part in parts if isinstance(part, (int, float))))


def tokens_in_context(context_window: Mapping[str, object]) -> int:
    size = context_window.get("context_window_size")
    used_pct = context_window.get("used_percentage")
    if not isinstance(size, (int, float)) or not isinstance(used_pct, (int, float)):
        return context_tokens(context_window)
    return context_tokens(context_window) or int(size * used_pct / 100)


def record_context_usage(session_id: str, context_window: Mapping[str, object], cost_usd: float | None = None) -> None:
    if not session_id or not isinstance(context_window, Mapping):
        return
    size = context_window.get("context_window_size")
    used_pct = context_window.get("used_percentage")
    if not isinstance(size, (int, float)) or not isinstance(used_pct, (int, float)) or size <= 0:
        return
    path = _snapshot_path(session_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.parent.chmod(0o700)
    snapshot = {
        "used_tokens": tokens_in_context(context_window),
        "context_window_size": int(size),
        "used_pct": float(used_pct),
        "updated_at": time.time(),
    }
    if isinstance(cost_usd, (int, float)):
        snapshot["cost_usd"] = float(cost_usd)
    if (window := window_in(os.environ)) is not None:
        snapshot["harness_window"] = window
    atomic_write(path, json.dumps(snapshot).encode(), 0o600)


def window_in(environ: Mapping[str, str]) -> int | None:
    value = environ.get(WINDOW_VARIABLE, "")
    return int(value) if value.isascii() and value.isdecimal() and int(value) > 0 else None


def harness_window(session_id: str) -> int | None:
    if not session_id:
        return None
    try:
        found = json.loads(_snapshot_path(session_id).read_text(encoding="utf-8")).get("harness_window")
    except (OSError, ValueError, AttributeError):
        return None
    return found if isinstance(found, int) else None


def used_tokens(session_id: str) -> int | None:
    if not session_id:
        return None
    try:
        return int(json.loads(_snapshot_path(session_id).read_text(encoding="utf-8"))["used_tokens"])
    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
        return None


def left_pct(session_id: str) -> float | None:
    """The percent of the model's window still free, as the harness last reported it."""
    try:
        return 100 - float(json.loads(_snapshot_path(session_id).read_text(encoding="utf-8"))["used_pct"])
    except (OSError, ValueError, TypeError, KeyError):
        return None


def forget(session_id: str) -> None:
    """Drop the size read before a compaction; the status line writes the new one."""
    _snapshot_path(session_id).unlink(missing_ok=True)


def session_cost(session_id: str) -> float | None:
    if not session_id:
        return None
    try:
        return float(json.loads(_snapshot_path(session_id).read_text(encoding="utf-8"))["cost_usd"])
    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
        return None
