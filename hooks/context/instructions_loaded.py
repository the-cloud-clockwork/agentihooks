from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from hooks.context import injection_trace

LAYER = "instructions"


def _characters(path: Path) -> int | None:
    try:
        return len(path.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return None


def log_path() -> Path:
    from hooks import config

    return Path(config.AGENTIHOOKS_HOME) / "logs" / "instructions.jsonl"


def record(payload: Mapping[str, Any]) -> None:
    file, reason = str(payload.get("file_path") or ""), str(payload.get("load_reason") or "")
    session = str(payload.get("session_id") or "")
    if not file or not session:
        return
    size = _characters(Path(file))
    locator = {"path": file, "reason": reason, "characters": size}
    kind = str(payload.get("memory_type") or "unknown")
    injection_trace.record(session, LAYER, file, f"{kind} loaded by {reason}", locator)
    row = {"session": session, "reason": reason, "path": file, "chars": size, "at": datetime.now(UTC).isoformat()}
    path = log_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as output:
        output.write(json.dumps(row) + "\n")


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
