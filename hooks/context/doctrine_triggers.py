"""The sections a disclosed home tells whole on the first tool call that matches a section's trigger.

Each is an entry in the shape of an enforcement, so its delivery, once per session and again after a compaction, is the
one enforcements have.
"""

from __future__ import annotations

import json
import logging
import re
import shlex
from collections.abc import Callable, Generator
from contextlib import contextmanager
from functools import partial
from hashlib import sha256
from pathlib import Path, PurePath
from typing import Any, cast
from urllib.parse import quote

from hooks.compat import fcntl
from hooks.context import injection_trace, tool_matcher
from hooks.doctrine.index import served
from hooks.targets import codex_home, copilot_home, current_target
from scripts.aicode_tokens import atomic_write
from scripts.claude_config import claude_home

SECTION = "section"
INDEX = Path("doctrine", "index.json")
WHOLE_LIMIT = 2_000
COMPILED_ID = re.compile(r"^([^/#.]+)\.(\d+(?:\.\d+)*)$")


def session_home() -> Path:
    return {"codex": codex_home, "copilot": copilot_home}.get(current_target(), claude_home)()


def _sections(home: Path) -> dict[str, dict[str, Any]]:
    try:
        record: object = json.loads((home / INDEX).read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(record, dict):
        return {}
    sidecar = cast(dict[str, Any], cast(dict[str, Any], record).get("sidecar") or {})
    return cast(dict[str, dict[str, Any]], sidecar.get("sections") or {})


def _address(doc_id: str) -> str:
    """The address the document list prints for a section, whichever way its number is joined to its document."""
    name = COMPILED_ID.sub(r"\1#\2", doc_id)
    return served(name.partition("#")[0], name)[1]


def _message(doc_id: str, digest: str, home: Path, whole: str = "", *, etag: str = "") -> str:
    uri = _address(doc_id)
    etag = etag or sha256(_text(home, doc_id).encode()).hexdigest()
    read = f"agentihooks doctrine read {shlex.quote(doc_id)} --home {shlex.quote(str(home))}"
    tail = f"\n→ {uri}\nETag: {etag}\nRead it whole: {read}"
    head = f"=== DOCTRINE ===\n{doc_id}: "
    room = max(0, WHOLE_LIMIT - len(head) - len(tail))
    digest = digest if len(digest) <= room else digest[: max(0, room - 1)] + "…"
    told = head + digest + tail
    return f"{told}\n\n{whole}" if whole and len(told) + 2 + len(whole) <= WHOLE_LIMIT else told


def _whole(home: Path, doc_id: str) -> str:
    """The section's whole text when the home holds it within WHOLE_LIMIT characters, else nothing."""
    from scripts.profiles import doctrine

    try:
        text = doctrine.read(home, doc_id).strip()
    except (OSError, ValueError, KeyError):
        return ""
    return text if len(text) <= WHOLE_LIMIT else ""


def section_message(doc_id: str, home: Path | None = None) -> str:
    """The digest and read command of one section of *home*, by default this session's; ValueError when it has none."""
    root = session_home() if home is None else home
    digest = str(_sections(root).get(doc_id, {}).get("digest") or "")
    if not digest:
        raise ValueError(f"no digest for {doc_id} in {root}; agentihooks doctrine index lists the ids of a home")
    return _message(doc_id, digest, root)


def section_told(entry: dict[str, Any]) -> tuple[str, str]:
    """The record's field for the text a section enforcement is told in this session's home, and that text."""
    own = str(entry.get("message") or "")
    try:
        return "section_digest", section_message(str(entry.get("section", "")))
    except ValueError as e:
        return ("section_short_text", own) if own else ("section_unavailable", f"SECTION UNAVAILABLE: {e}")


def entries() -> list[dict[str, Any]]:
    home = session_home()
    result: list[dict[str, Any]] = []
    for row in table(home):
        identifier = row["id"]
        etag = sha256(_text(home, identifier).encode()).hexdigest()
        result.append(
            {
                **row,
                "uri": _address(identifier),
                "etag": etag,
                "message": _message(identifier, row["digest"], home, _whole(home, identifier), etag=etag),
            }
        )
    return result


def _text(home: Path, identifier: str) -> str:
    from scripts.profiles import doctrine

    try:
        return doctrine.read(home, identifier)
    except (OSError, ValueError, KeyError):
        return ""


def table(home: Path) -> list[dict[str, Any]]:
    path = home / ".agentihooks-triggers.json"
    try:
        rows: object = json.loads(path.read_text())
    except FileNotFoundError:
        rows = {
            identifier: {
                "id": identifier,
                "digest": section["digest"],
                "tools": section.get("triggers", []),
                "paths": section.get("paths", []),
                "content": section.get("content", []),
            }
            for identifier, section in _sections(home).items()
        }
    except (OSError, ValueError):
        return []
    if not isinstance(rows, dict):
        return []
    result: list[dict[str, Any]] = []
    for identifier, value in cast(dict[str, Any], rows).items():
        if not isinstance(value, dict):
            continue
        row = cast(dict[str, Any], value)
        if any(row.get(kind) for kind in ("tools", "paths", "content")):
            result.append(
                {
                    "id": identifier,
                    "digest": str(row.get("digest") or ""),
                    **{kind: row.get(kind, []) for kind in ("tools", "paths", "content")},
                }
            )
    return result


def _matches(row: dict[str, Any], tool_name: str, tool_input: dict[str, Any]) -> bool:
    for matcher in row["tools"]:
        try:
            matches = cast(Callable[[str, dict[str, Any]], bool], tool_matcher.parse(matcher).matches)
            if matches(tool_name, tool_input):
                return True
        except ValueError as error:
            logging.warning(f"invalid doctrine tool trigger: {error}")
    for field in ("file_path", "notebook_path"):
        path = str(tool_input.get(field) or "")
        if path and any(
            PurePath(path).match(pattern) or (pattern.startswith("**/") and PurePath(path).match(pattern[3:]))
            for pattern in row["paths"]
        ):
            return True
    for pattern in row["content"]:
        try:
            if any(re.search(pattern, str(tool_input.get(field) or "")) for field in ("content", "new_string")):
                return True
        except re.error as error:
            logging.warning(f"invalid doctrine content trigger: {error}")
    return False


@contextmanager
def _state(session_id: str) -> Generator[dict[str, list[str]], None, None]:
    from hooks.config import AGENTIHOOKS_HOME

    path = AGENTIHOOKS_HOME / "doctrine_triggers" / f"{quote(session_id, safe='')}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a+") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            try:
                raw: object = json.loads(path.read_text())
            except (OSError, ValueError):
                raw = {}
            state = cast(dict[str, list[str]], raw) if isinstance(raw, dict) else {}
            before = json.dumps(state)
            yield state
            after = json.dumps(state)
            if after != before:
                atomic_write(path, after.encode(), 0o600)
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def _claim(session_id: str, rows: list[dict[str, Any]], agent_id: str = "") -> list[dict[str, Any]]:
    with _state(session_id) as state:
        told = state.get(agent_id, [])
        fresh = [row for row in rows if row["id"] not in told]
        if fresh:
            state[agent_id] = [*told, *(row["id"] for row in fresh)]
    for row in fresh:
        injection_trace.record(
            session_id, "doctrine", row["id"], row["digest"], {"uri": row["uri"], "etag": row["etag"]}
        )
    return fresh


def due(
    session_id: str, tool_name: str, tool_input: dict[str, Any], *, claim: bool = True, agent_id: str = ""
) -> list[dict[str, Any]]:
    if not session_id:
        return []
    rows = [row for row in entries() if _matches(row, tool_name, tool_input)]
    if not rows:
        return []
    if claim:
        return _claim(session_id, rows, agent_id)
    with _state(session_id) as state:
        return [row for row in rows if row["id"] not in state.get(agent_id, [])]


def blocks(payload: dict[str, Any], session_id: str, tool_name: str) -> list[tuple[str, str]]:
    return [
        ("doctrine", row["message"])
        for row in due(
            session_id, tool_name, payload.get("tool_input") or {}, claim=False, agent_id=payload.get("agent_id", "")
        )
    ]


def claim_told(payload: dict[str, Any], session_id: str, tool_name: str, context: str) -> None:
    if not context:
        return
    agent_id = payload.get("agent_id", "")
    rows = due(session_id, tool_name, payload.get("tool_input") or {}, claim=False, agent_id=agent_id)
    _claim(session_id, [row for row in rows if row["message"] in context], agent_id)


def reset(session_id: str) -> None:
    if session_id:
        with _state(session_id) as state:
            state.clear()


def inject_after_tool(payload: dict[str, Any]) -> None:
    from hooks.common import inject_context
    from hooks.targets import emitter

    session_id, tool_name = payload.get("session_id", ""), payload.get("tool_name", "")
    for row in due(
        session_id,
        tool_name,
        payload.get("tool_input") or {},
        claim=False,
        agent_id=payload.get("agent_id", ""),
    ):
        inject_context(row["message"], also_log=False, skip_compression=True, kind="doctrine")
        emitter.when_last_sent(partial(claim_told, payload, session_id, tool_name, row["message"]))
