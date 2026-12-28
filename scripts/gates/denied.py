"""Give back what the counting gates spent on a call the PreToolUse hook denied, since a denied call never runs."""

from pathlib import Path
from typing import Any

from scripts.gates.base import Call, Who
from scripts.gates.budget import Budget
from scripts.gates.reruns import RerunBudget
from scripts.gates.subagents import SubagentBudget, release_readers


def released(payload: dict[str, Any], home: Path | None = None) -> None:
    call = Call.from_payload(payload)
    for gate in (RerunBudget(), SubagentBudget()):
        if gate.matches(call):
            Budget(Who.from_env().swarm, gate.name, home).refund(call.tool_use_id)  # pyright: ignore[reportUnknownMemberType]
    release_readers(Who.from_env(), call.tool_use_id, home)  # pyright: ignore[reportUnknownMemberType]
