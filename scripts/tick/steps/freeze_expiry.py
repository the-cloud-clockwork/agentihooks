"""The freeze expiry step of the tick: once a freeze or focus row reaches its end date, the swarm sends one
freeze_expire write that drops every ended row from the ledger."""

from typing import Any
from uuid import uuid4

from scripts.swarm.ledger_client import LedgerRefused
from scripts.swarm_ledger.ledger_freezes import FILER, ends
from scripts.tick import registry
from scripts.tick.deadline import Deadline
from scripts.tick.ports.tools import Tools
from scripts.tick.step import Lane
from scripts.tick.steps import CallStep, hook_domains
from scripts.tick.steps.host import Get, held


def _freeze_expiry(cli: Any, get: Get) -> list[str]:
    """Send freeze_expire when some freeze or focus row in the pass ledger has reached its end date."""
    tools: Tools | None = get("tools")
    if tools is None:
        return []
    now: int = cli.now_ms()
    rows: list[dict[str, Any]] = get("doc").get("freezes") or []
    ended = [row["target"] for row in rows if ends(row) <= now]
    if not ended:
        return []
    deadline: Deadline = get("deadline")
    operation = {"op": "freeze_expire", "id": f"freeze_expire-{uuid4().hex[:10]}", "by": FILER}
    try:
        tools.ledger.mutate([operation], deadline=deadline)
    except LedgerRefused as exc:
        return [f"refused freeze expiry: {exc}"]
    return [f"ended {len(ended)} freeze and focus rows by age: {' '.join(ended)}"]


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
