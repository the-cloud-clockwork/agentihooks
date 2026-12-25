"""Reads one Claude or Codex transcript into catalog events with the byte range each came from.

A project comes only from an explicit absolute folder alias; a matching basename never attributes an event, and
unknown attribution stays null.
"""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import PurePosixPath

from hooks.memory.records import TurnState, normalize_entries

PROVIDERS = ("claude", "codex")


@dataclass(frozen=True)
class SourceRead:
    events: list[dict]
    losses: list[dict]
    metadata: dict


def _absolute(folder: str) -> bool:
    path = PurePosixPath(folder)
    return path.is_absolute() and ".." not in path.parts


def resolve_project(cwd: object, aliases: Mapping[str, str]) -> str | None:
    if not isinstance(cwd, str) or not _absolute(cwd):
        return None
    matches = [folder for folder in aliases if PurePosixPath(cwd).is_relative_to(folder)]
    return aliases[max(matches)] if matches else None


def _observed(provider: str, entry: dict) -> tuple[object, object, object]:
    if provider == "claude":
        return entry.get("sessionId"), entry.get("version"), entry.get("cwd")
    payload = entry.get("payload")
    payload = payload if isinstance(payload, dict) else {}
    kind = entry.get("type")
    cwd = payload.get("cwd") if kind in ("session_meta", "turn_context") else None
    if kind != "session_meta":
        return None, None, cwd
    return payload.get("id"), payload.get("cli_version"), cwd


def _text(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _observe(provider: str, entry: dict, metadata: dict) -> str | None:
    session, version, cwd = (_text(value) for value in _observed(provider, entry))
    metadata["native_session_id"] = metadata["native_session_id"] or session
    metadata["provider_version"] = metadata["provider_version"] or version
    if cwd and cwd not in metadata["working_folders"]:
        metadata["working_folders"].append(cwd)
    time = _text(entry.get("timestamp"))
    if time:
        metadata["first_event_time"] = metadata["first_event_time"] or time
        metadata["last_event_time"] = time
    return cwd


def _entry(piece: bytes) -> tuple[dict | None, bool]:
    try:
        entry = json.loads(piece.decode())
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None, False
    return (entry if isinstance(entry, dict) else None), True


def _events(provider: str, entry: dict, turn: TurnState, first: int, base: dict) -> list[dict]:
    time = _text(entry.get("timestamp"))
    return [
        {
            **base,
            "sequence": first + index,
            "record": {**{key: value for key, value in record.items() if key != "raw"}, "source_time": time},
        }
        for index, record in enumerate(normalize_entries(provider, [entry], turn))
    ]


def read_source(provider: str, data: bytes, aliases: Mapping[str, str]) -> SourceRead:
    metadata = dict.fromkeys(("native_session_id", "provider_version", "first_event_time", "last_event_time"))
    metadata["working_folders"] = []
    events, losses, turn, cwd, offset = [], [], TurnState(), None, 0
    pieces = data.split(b"\n")
    for index, piece in enumerate(pieces):
        span = {"byte_start": offset, "byte_end": offset + len(piece)}
        offset += len(piece) + 1
        if not piece.strip():
            continue
        entry, parsed = _entry(piece)
        if entry is None:
            reason = "unparseable line" if parsed or index < len(pieces) - 1 else "truncated final line"
            losses.append({**span, "reason": reason})
            continue
        cwd = _observe(provider, entry, metadata) or cwd
        events += _events(provider, entry, turn, len(events) + 1, {**span, "project_id": resolve_project(cwd, aliases)})
    return SourceRead(events, losses, metadata)
