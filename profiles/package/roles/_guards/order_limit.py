"""Refuses a swarm master's start of a builder while a time limit the operator typed has passed, is not closed and has
no expert started on it. A call that starts an expert passes and opens the other builders again. Every other session
passes, and a clock that cannot be read lets the call through and says so in the session's context."""

import json
import sys
from datetime import UTC, datetime
from typing import Any

READERS = frozenset(
    {
        "explore",
        "scouter",
        "plan",
        "code-reviewer",
        "infra-scout",
        "error-researcher",
        "claude-code-guide",
        "task-completion-reviewer",
        "priorities-triage",
    }
)
SUB_AGENTS = frozenset({"agent", "task"})
LAUNCH = "init-agent"
HANDOFF = "--handoff"
BROKEN = "order limit guard: the operator's time limits could not be read ({error}); this call passes unchecked."


def command_words(payload: dict[str, Any]) -> list[str]:
    return str((payload.get("tool_input") or {}).get("command") or "").split()


def starts_expert(payload: dict[str, Any]) -> bool:
    """Whether the call starts an expert: a sub agent whose name or type holds the word expert, or an agentihooks
    command that names an expert and starts a session."""
    inputs = payload.get("tool_input") or {}
    if str(payload.get("tool_name", "")).lower() in SUB_AGENTS:
        return "expert" in f"{inputs.get('name') or ''} {inputs.get('subagent_type') or ''}".lower()
    found = command_words(payload)
    names = any("expert" in word for word in found)
    return names and any(word.endswith("agentihooks") for word in found) and bool({"start", LAUNCH} & set(found))


def starts_builder(payload: dict[str, Any]) -> bool:
    """Whether the call starts a builder: a sub agent that is no plain reader, or a new agent session that is not
    the master's own handoff."""
    tool = str(payload.get("tool_name", "")).lower()
    if tool in SUB_AGENTS:
        return str((payload.get("tool_input") or {}).get("subagent_type") or "").lower() not in READERS
    found = command_words(payload)
    return LAUNCH in found and not any(word.startswith(HANDOFF) for word in found)


def deny_reason(payload: dict[str, Any]) -> str:
    """The refusal with the operator's words and how late the limit is, empty for every call that passes."""
    from hooks.context import master_checkpoints, master_coding
    from scripts.swarm import limits

    session = str(payload.get("session_id") or "")
    slug = master_checkpoints.slug_for(session) if master_coding.is_master(session) else ""
    if not slug:
        return ""
    now = datetime.now(UTC)
    if starts_expert(payload):
        limits.expert_started(slug, now)
        return ""
    return limits.refusal(slug, now) if starts_builder(payload) else ""


def main() -> int:
    try:
        reason = deny_reason(json.load(sys.stdin))
    except Exception as error:
        print(BROKEN.format(error=error))
        return 0
    if reason:
        print(reason, file=sys.stderr)
        return 2
    return 0
