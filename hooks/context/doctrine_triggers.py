"""The digests a disclosed home tells on the first tool call that matches a section's trigger.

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
INDEX = Path("doctrine", "index.json")


def _home() -> Path:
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


def _message(doc_id: str, digest: str, home: Path) -> str:
    read = f"agentihooks doctrine read {shlex.quote(doc_id)} --home {shlex.quote(str(home))}"
    return f"=== DOCTRINE ===\n{doc_id}: {digest}\nRead it whole: {read}"


def entries() -> list[dict[str, Any]]:
    """One entry per section with triggers in this session's own home."""
    home = _home()
    return [
        {
            "id": f"{TYPE}:{doc_id}",
            "type": TYPE,
            "matcher": "+".join(section["triggers"]),
            "message": _message(doc_id, section["digest"], home),
        }
        for doc_id, section in _sections(home).items()
        if section["triggers"]
    ]
