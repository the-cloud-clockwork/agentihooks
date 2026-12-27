"""Refuses a master's start of a builder, in a ledger or a quick swarm, while a time limit the operator typed has
passed, is not closed and has no expert started on it. A call that starts an expert passes and opens the other builders
again. Every other session passes, and a clock that cannot be read lets the call through and says so in the session's
context."""

import json
import os
import re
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
NAMED = re.compile(r"--name[= ]+['\"]?([^\s'\"]+)")
QUICK_SIGNS = ("HERDR_PANE_ID", "AGENTIHOOKS_QUICK_DIR")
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


def expert_order(payload: dict[str, Any]) -> tuple[str, str]:
    """The order text of an expert this call starts and the expert's name: a sub agent's prompt, or the command of a
    new session. An expert start of a swarm names its lineage itself once it started."""
    inputs = payload.get("tool_input") or {}
    if str(payload.get("tool_name", "")).lower() in SUB_AGENTS:
        return str(inputs.get("prompt") or ""), str(inputs.get("name") or inputs.get("subagent_type") or "")
    command = str(inputs.get("command") or "") if LAUNCH in command_words(payload) else ""
    named = NAMED.search(command)
    return command, named[1] if named else ""


def starts_builder(payload: dict[str, Any]) -> bool:
    """Whether the call starts a builder: a sub agent that is no plain reader, or a new agent session that is not
    the master's own handoff."""
    tool = str(payload.get("tool_name", "")).lower()
    if tool in SUB_AGENTS:
        return str((payload.get("tool_input") or {}).get("subagent_type") or "").lower() not in READERS
    found = command_words(payload)
    return LAUNCH in found and not any(word.startswith(HANDOFF) for word in found)


def sends_to_seat(payload: dict[str, Any]) -> bool:
    """Whether the command is one message of a quick seat to another; the words inside another command never count."""
    found = command_words(payload)
    return found[1:3] == ["quick", "send"] and found[0].endswith("agentihooks") and LAUNCH not in found


def ledger_slug(session: str) -> str:
    """The swarm this session is the ledger master of, empty for every other session."""
    from hooks.context import master_coding

    if not master_coding.is_master(session):
        return ""
    from hooks.context import master_checkpoints

    return master_checkpoints.slug_for(session)


def quick_folder() -> str:
    """The folder of the quick swarm this session is the master of; a session outside herdr is none and loads nothing."""
    if not any(os.environ.get(name) for name in QUICK_SIGNS):
        return ""
    from scripts.quick import member

    return member.master_folder(os.environ)


def deny_reason(payload: dict[str, Any]) -> str:
    """The refusal with the operator's words and how late the limit is, empty for every call that passes. A quick
    master's message to a seat that names the id of a late limit counts as somebody put on it. It runs in every
    session, so a call that starts nobody and a session that is no master end before the limits are loaded."""
    sends, expert = sends_to_seat(payload), starts_expert(payload)
    if not (sends or expert or starts_builder(payload)):
        return ""
    slug = "" if sends else ledger_slug(str(payload.get("session_id") or ""))
    folder = quick_folder()
    if not (slug or folder):
        return ""
    from scripts.swarm import limits

    now = datetime.now(UTC)
    if sends:
        limits.assign(folder, " ".join(command_words(payload)), now)
        return ""
    keys = [key for key in (slug, folder) if key]
    if expert:
        for key in keys:
            limits.staff(key, *expert_order(payload), now)
    reason = "\n".join(filter(None, (limits.refusal(key, now, expert) for key in keys)))
    if (
        not expert
        and slug
        and not reason
        and any(datetime.fromisoformat(limit.due) <= now for limit in limits.opened(slug))
    ):
        from scripts.gates.base import Who
        from scripts.gates.enforcement import ORDER_EXPERT
        from scripts.swarm import hold_expiry
        from scripts.swarm.store import connect

        store = connect()
        stricter = limits.live_refusal(store, slug, now) if hold_expiry.live(store.redis, ORDER_EXPERT.name) else ""
        who = Who(name=os.environ.get("AGENTIHOOKS_AGENT_NAME", ""), swarm=slug, task="master")
        if stricter and ORDER_EXPERT.allows(store, who, str(payload.get("tool_name") or ""), stricter):
            return stricter
    return reason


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
