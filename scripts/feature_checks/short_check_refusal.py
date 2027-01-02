"""Live check that the refusal about a missing fresh session check names the command that lists the checks instead of
every name, and that a close whose named check this build lacks is refused without an alert, asked of the installed rule
and ledger over one task held in memory."""

from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

LONGEST = 600


def holds() -> bool:
    from scripts.swarm import fresh_proof

    checks = {f"probe-check-number-{number}": bool for number in range(800)}
    with (
        patch.object(fresh_proof, "CHECKS", checks),
        patch.object(fresh_proof, "served", return_value=frozenset()),
        patch.object(fresh_proof, "_read", return_value={"type": "file"}),
    ):
        unnamed, unbuilt = (refusal(name) for name in ("", "made-by-a-newer-build"))
    return (
        all(fresh_proof.NAMELESS in text and len(text) < LONGEST for text in (unnamed, unbuilt))
        and "agentihooks ledger fresh-checks" in unnamed
        and (alerts(unnamed), alerts(unbuilt)) == (1, 0)
    )


def refusal(name: str) -> str:
    from scripts.swarm import fresh_proof

    task = {"id": "t-probe-check", "change": "fix", fresh_proof.FIELD: name}
    unproven = MagicMock()
    unproven.hget.return_value = None
    return fresh_proof.require(unproven, "probe", task, landing=lambda row: None)


def alerts(text: str) -> int:
    """How many alerts the ledger raises for a close it refuses with this text."""
    from scripts.swarm_ledger.repository import mutation

    def gated(gate: Any, doc: dict[str, Any], op: dict[str, Any], ctx: Any) -> bool:
        ctx.refused.append(text)
        return False

    ctx = SimpleNamespace(refused=[], rev=1, at=1, dirty=False, author=str)
    doc: dict[str, Any] = {}
    op = {"op": "task_update", "id": "probe", "by": "probe", "item": "tasks/t-probe-check"}
    rejected: list[str] = []
    mutation.run(doc, ctx, SimpleNamespace(gated=gated), None, [op], rejected)
    return len(doc["alerts"]) if rejected == ["probe"] else -1
