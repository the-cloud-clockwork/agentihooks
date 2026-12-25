"""Accounting of the instruction files Claude Code reads into a session after its start.

Each load is one row of the injection trace. The load at the start is measured by `agentihooks profile measure --static`,
and the matcher of the base settings leaves it out, because every file starts one hook process.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from hooks.context import injection_trace

LAYER = "instructions"
START = "session_start"


def _characters(path: Path) -> int | None:
    try:
        return len(path.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return None


def record(payload: Mapping[str, Any]) -> None:
    """Add one loaded file to the session's trace: where it is, why it was loaded and its size."""
    file, reason = str(payload.get("file_path") or ""), str(payload.get("load_reason") or "")
    if not file or reason == START:
        return
    size = _characters(Path(file))
    locator = {"path": file, "reason": reason, "characters": size}
    kind = str(payload.get("memory_type") or "unknown")
    injection_trace.record(str(payload.get("session_id") or ""), LAYER, file, f"{kind} loaded by {reason}", locator)


def totals(session_id: str) -> dict[str, tuple[int, int]]:
    """Per load reason, how many files the session was given and their characters."""
    found: dict[str, tuple[int, int]] = {}
    for row in injection_trace.trace(session_id):
        if row.get("layer") != LAYER:
            continue
        reason = str(row["locator"].get("reason") or "unknown")
        files, characters = found.get(reason, (0, 0))
        found[reason] = (files + 1, characters + (row["locator"].get("characters") or 0))
    return found
