"""The freeze expiry step of the tick: while the ledger still stores a row of the deleted freeze verb, the swarm
sends one freeze_expire write that drops every such row from the ledger. A focus row never ends by time, so it
never causes this write."""

from typing import Any
from uuid import uuid4

from scripts.swarm.ledger_client import LedgerRefused
from scripts.swarm_ledger.ledger_freezes import FILER, ended
from scripts.tick import registry
from scripts.tick.deadline import Deadline
from scripts.tick.ports.tools import Tools
from scripts.tick.step import Lane
from scripts.tick.steps import CallStep, hook_domains
from scripts.tick.steps.host import Get, held


def _freeze_expiry(cli: Any, get: Get) -> list[str]:
    """Send freeze_expire while the ledger still stores a row of the deleted freeze verb; a focus row never triggers
    this write, whatever its age."""
    tools: Tools | None = get("tools")
    if tools is None:
        return []
    now: int = cli.now_ms()
    rows: list[dict[str, Any]] = get("doc").get("freezes") or []
    gone = [row["target"] for row in rows if ended(row, now)]
    if not gone:
        return []
    deadline: Deadline = get("deadline")
    operation = {"op": "freeze_expire", "id": f"freeze_expire-{uuid4().hex[:10]}", "by": FILER}
    try:
        tools.ledger.mutate([operation], deadline=deadline)
    except LedgerRefused as exc:
        return [f"refused freeze expiry: {exc}"]
    return [f"ended {len(gone)} stored freeze rows: {' '.join(gone)}"]


registry.register(
    CallStep(
        "freeze expiry",
        "wrapper phases",
        held(_freeze_expiry),
        needs=frozenset(),
        reads=hook_domains("doc"),
        writes=frozenset(),
        lane=Lane("slow"),
        effects=frozenset({"ledger"}),
        feature="swarm-freeze-expiry",
    )
)
