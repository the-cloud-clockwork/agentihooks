"""File read deduplication: refuses a Read of lines the session already holds.

One kept state per session names, for the session and each of its sub agents, the files read, the lines delivered and the
mtime they were read at. A changed mtime lets the next read through. The state ends with the session, after its lifetime
or at a compaction, which drops the text it speaks of.
"""

import re
import sys
from pathlib import Path
from typing import Any

from hooks import state_file

KEPT = "file_read_ranges"


def _get_mtime(file_path: str) -> float | None:
    """Return the file modification time when it is available."""
    try:
        return Path(file_path).stat().st_mtime
    except OSError:
        return None


def _session(scope: str) -> str:
    """The session of a scope, which may name a sub agent after a slash."""
    return scope.partition("/")[0]


def _read_ranges(scope: str, file_path: str) -> list[tuple[int, int]]:
    from hooks.config import FILE_READ_CACHE_TTL

    kept = state_file.read(KEPT, _session(scope), FILE_READ_CACHE_TTL).get(scope, {}).get(file_path)
    current_mtime = _get_mtime(file_path)
    if kept is None or current_mtime is None or abs(kept["mtime"] - current_mtime) >= 0.001:
        return []
    return [(start, end) for start, end in kept["ranges"]]


def _merge_ranges(ranges: list[tuple[int, int]]) -> list[tuple[int, int]]:
    merged: list[tuple[int, int]] = []
    for start, end in sorted(ranges):
        if merged and start <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def was_file_read(session_id: str, file_path: str, offset: int = 1, limit: int | None = None) -> bool:
    """Return whether every requested line was delivered for this file revision."""
    end = offset + limit - 1 if limit is not None else sys.maxsize
    return any(start <= offset and stop >= end for start, stop in _read_ranges(session_id, file_path))


def mark_file_read(session_id: str, file_path: str, start: int = 1, end: int = sys.maxsize) -> None:
    """Record delivered lines, retaining coverage only for the current revision."""
    from hooks.config import FILE_READ_CACHE_TTL

    mtime = _get_mtime(file_path)
    if mtime is None:
        return
    ranges = _merge_ranges([*_read_ranges(session_id, file_path), (start, end)])

    def add(kept: dict[str, Any]) -> None:
        kept.setdefault(session_id, {})[file_path] = {"mtime": mtime, "ranges": ranges}

    state_file.update(KEPT, _session(session_id), FILE_READ_CACHE_TTL, add)


def _delivered_ranges(response: Any) -> list[tuple[int, int]]:
    if isinstance(response, dict):
        file = response.get("file", {})
        start = file.get("startLine")
        count = file.get("numLines")
        total = file.get("totalLines")
        if isinstance(start, int) and isinstance(count, int) and start > 0 and count > 0:
            end = start + count - 1
            if isinstance(total, int) and end == total:
                end = sys.maxsize
            return [(start, end)]
        return []
    if isinstance(response, str):
        lines = [int(number) for number in re.findall(r"^\s*(\d+)→", response, re.MULTILINE)]
        return _merge_ranges([(number, number) for number in lines])
    return []


def _read_scope(payload: dict[str, Any]) -> str:
    """Return the session id, narrowed to the calling sub agent when the payload names one."""
    session_id = payload.get("session_id", "")
    agent_id = payload.get("agent_id")
    return f"{session_id}/{agent_id}" if session_id and agent_id else session_id


def mark_read_result(payload: dict[str, Any]) -> None:
    """Record only successful Read output whose delivered lines are known."""
    response = payload.get("tool_response", payload.get("tool_output"))
    if payload.get("is_error") or isinstance(response, dict) and response.get("is_error"):
        return
    scope = _read_scope(payload)
    file_path = payload.get("tool_input", {}).get("file_path", "")
    if not scope or not file_path:
        return
    for start, end in _delivered_ranges(response):
        mark_file_read(scope, file_path, start, end)


def _pending_brief(payload: dict[str, Any]) -> bool:
    """Whether the Read is of the saved seat brief the first read gate still waits for: its pages stay readable
    until the gate has counted every line."""
    from scripts.gates import first_read

    tool_input: Any = payload.get("tool_input")
    try:
        return first_read.pending_read(str(payload.get("session_id") or ""), str(tool_input["file_path"]))
    except (KeyError, TypeError, OSError, ValueError, RuntimeError):
        return False


def check_and_block_redundant_read(payload: dict[str, Any]) -> None:
    """Refuse a Read only when all requested lines are already in context."""
    from hooks.hook_manager import BlockAction

    scope = _read_scope(payload)
    tool_input = payload.get("tool_input", {}) or {}
    file_path = tool_input.get("file_path", "")
    if not scope or not file_path:
        return
    if was_file_read(scope, file_path, tool_input.get("offset", 1), tool_input.get("limit")) and not _pending_brief(
        payload
    ):
        raise BlockAction(
            f"File {file_path} is already in context from this session. "
            "Use the content already available rather than re-reading."
        )


def clear_session_cache(session_id: str) -> None:
    """Forget every read of the session and of its sub agents."""
    state_file.drop(KEPT, session_id)
