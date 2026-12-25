"""Amygdala hook — file-based emergency signal reader.

Checks for amygdala-active.md on every UserPromptSubmit (O(1) stat).
If file exists and severity >= critical, publishes to the
alert channel of its brain with persistent=True. File absence = all clear.

This is faster than waiting for brain_adapter's 30-turn refresh cycle.
The file is written by amygdala.py (brain-tools) which consumes Redis
Streams events and classifies severity deterministically.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from hooks.context.broadcast import ALERT_CHANNEL, reconcile_channel_broadcasts, retire_channel_source

SOURCE = "amygdala-hook"
_SIGNAL_PATH: str = os.getenv("AMYGDALA_SIGNAL_PATH", "")


def _parse_frontmatter(text: str) -> tuple[dict, str]:
    """Minimal frontmatter parser (no PyYAML dep)."""
    if not text.startswith("---"):
        return {}, text
    parts = text.split("---", 2)
    if len(parts) < 3:
        return {}, text
    fm = {}
    for line in parts[1].strip().splitlines():
        if ":" in line:
            key, _, val = line.partition(":")
            fm[key.strip()] = val.strip()
    return fm, parts[2].strip()


def alert_channel() -> str:
    """Without a brain URL the signal file counts as its own brain, whatever feed folder the session reads."""
    from hooks._brain_http import brain_http_enabled
    from hooks.context.brain_adapter import brain_id
    from scripts.swarm_v2.keyspace import brain_identity

    brain = brain_id() if brain_http_enabled() else brain_identity(path=_SIGNAL_PATH)
    return f"{ALERT_CHANNEL}@{brain}"


def _settle(desired: list[dict[str, Any]]) -> None:
    """Make this brain's alerts the desired ones and drop those an older install left on the shared channel."""
    reconcile_channel_broadcasts(alert_channel(), desired)
    retire_channel_source(ALERT_CHANNEL, SOURCE)


def _check_via_http() -> bool:
    """Poll kb-router /signal. Returns True when handled (even if no signal).

    A transient HTTP error leaves the prior state alone.
    """
    from hooks._brain_http import brain_http_enabled, get

    if not brain_http_enabled():
        return False

    payload = get("/signal")
    if payload is None:
        return True

    active = bool(payload.get("active"))

    if not active:
        _settle([])
        return True

    severity = payload.get("severity") or "critical"
    title = payload.get("title") or "AMYGDALA ALERT"
    body = payload.get("content") or ""

    _settle([{"message": f"[{title}]\n\n{body}", "severity": severity, "persistent": True, "source": SOURCE}])
    return True


def check_amygdala(session_id: str) -> None:
    """Called on every UserPromptSubmit. HTTP-first, filesystem fallback. A brain connector does this check itself."""
    from hooks.connectors import brain

    if brain.served() or _check_via_http():
        return

    if not _SIGNAL_PATH:
        return

    path = Path(_SIGNAL_PATH)
    if not path.exists():
        _settle([])
        return

    content = path.read_text()

    fm, body = _parse_frontmatter(content)
    severity = fm.get("severity", "critical")
    title = fm.get("title", "AMYGDALA ALERT")

    _settle([{"message": f"[{title}]\n\n{body}", "severity": severity, "persistent": True, "source": SOURCE}])


def clear_session_state(session_id: str) -> None:
    return None
