"""The sections a disclosed home tells whole on the first tool call that matches a section's trigger.

Each is an entry in the shape of an enforcement, so its delivery, once per session and again after a compaction, is the
one enforcements have.
"""

from __future__ import annotations

import json
import shlex
from pathlib import Path
from typing import Any, cast

from hooks.targets import codex_home, copilot_home, current_target
from scripts.claude_config import claude_home

TYPE = "doctrine"
SECTION = "section"
INDEX = Path("doctrine", "index.json")
WHOLE_LIMIT = 8_000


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


def _message(doc_id: str, digest: str, home: Path, whole: str = "") -> str:
    read = f"agentihooks doctrine read {shlex.quote(doc_id)} --home {shlex.quote(str(home))}"
    told = f"=== DOCTRINE ===\n{doc_id}: {digest}\nRead it whole: {read}"
    return f"{told}\n\n{whole}" if whole else told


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
    """One entry per section with triggers in this session's own home, telling the section whole when it fits."""
    home = session_home()
    return [
        {
            "id": f"{TYPE}:{doc_id}",
            "type": TYPE,
            "matcher": "+".join(section["triggers"]),
            "message": _message(doc_id, section["digest"], home, _whole(home, doc_id)),
        }
        for doc_id, section in _sections(home).items()
        if section["triggers"]
    ]
