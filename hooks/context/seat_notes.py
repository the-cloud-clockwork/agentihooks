"""The one line a swarm seated session gets on its first prompt and after each compaction: read the seat brief."""

import os
import re
from collections.abc import Mapping
from pathlib import Path

REMINDER = (
    "SEAT NOTES: run `agentihooks seat brief` before your first command: it prints the culture, handoff, latest "
    "recap and canon your seat holds whole, then its newest own notes within a byte budget, and names the command that reads the notes it left out."
)


def reminder(env: Mapping[str, str]) -> str:
    """The reminder for a session bound to a swarm seat, '' for any other session."""
    from scripts.swarm import naming

    slug = env.get("AGENTIHOOKS_SWARM")
    if not slug or not naming.lane_of(str(env.get("AGENTIHOOKS_AGENT_NAME"))):
        return ""
    return REMINDER


def inject(session_id: str = "") -> None:
    """Inject the reminder on the session's first UserPromptSubmit and once after each compaction; inject_context
    routes it into each target's context channel. A prompt without a session id gets the reminder and records
    nothing."""
    from hooks.common import inject_context

    line = reminder(os.environ)
    if not line:
        return
    if session_id:
        marker = _marker(session_id)
        if marker.exists():
            return
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.touch()
    inject_context(line)


def forget(session_id: str) -> None:
    """Forget that the session was told the reminder, so its next prompt tells it again; called at session start
    and at session end."""
    if session_id:
        _marker(session_id).unlink(missing_ok=True)


def _marker(session_id: str) -> Path:
    from hooks.config import AGENTIHOOKS_HOME

    return AGENTIHOOKS_HOME / "seat_notes" / (re.sub(r"[^A-Za-z0-9_.@-]", "_", session_id) + ".told")
