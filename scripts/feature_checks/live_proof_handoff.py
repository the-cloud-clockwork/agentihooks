"""Live check that a landed task declared as having no code left keeps that mark through handoffs, asked of the
installed declaration over a ledger row in memory."""

from types import SimpleNamespace
from typing import Any

SLUG, SEAT = "probe", "slave-2@probe"
LANDED = f"https://github.com/o/r/commit/{'c' * 40}"


def kept() -> bool:
    """Whether the mark holds the task for its closing seat after a first and a second handoff, and a task whose check
    failed still goes back to a builder."""
    from scripts.swarm import fresh_proof, live_proof, naming
    from scripts.swarm.store import AgentRecord

    agent = AgentRecord(naming.build("engineer", "abcdef", 1), "eng", "t1")

    def handed(row: dict[str, Any], seat: str) -> dict[str, Any]:
        """The row after its agent claimed it and handed it on."""
        claimed = {**row, "state": "claimed", "claimed_by": agent.name}

        def update(slug: str, task: str, fields: dict[str, Any], **_: Any) -> dict[str, Any]:
            return {**claimed, **fields, "claim_generation": claimed["claim_generation"] + 1}

        return live_proof.declare(SimpleNamespace(update_task=update), SLUG, agent, claimed, seat)

    task: dict[str, Any] = {"id": "t1", "claim_generation": 0, "proof": {"fix": LANDED}}
    first = handed(task, SEAT)
    marked = [first, handed(first, "")]
    failed = handed({**task, "awaiting": "fix"}, SEAT)
    return (
        all(row.get("awaiting") == live_proof.AWAITING and SEAT in fresh_proof.reason(row) for row in marked)
        and failed.get("awaiting") == "fix"
        and not fresh_proof.reason(failed)
    )
