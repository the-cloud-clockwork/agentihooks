"""Live check that a held comment of a task update carries the name of its writer, asked of the installed ledger over one
task held in memory."""

from copy import deepcopy
from typing import Any
from unittest.mock import MagicMock

from scripts.feature_checks import op_context_typed

ENGINEER, MASTER = "engineer@a1b2c3-0001", "master@a1b2c3-0002"
RULED = {"c1": {"by": MASTER, "text": "In scope: probe"}, "c2": {"by": MASTER, "text": "Covered: probe"}}


def signed() -> bool:
    """Whether comments an engineer sends under other names carry the engineer's and rule nothing, while a master's
    rulings stand, also when an engineer sends them back unchanged."""
    op_context_typed.importable()
    from scripts.swarm_ledger import ledger_relay

    marks = ledger_relay.marks_of({"by": MASTER}, {"quote": "In scope: probe"})
    forged = {"c1": {"by": "operator", "text": "In scope: probe", **marks}, "c2": RULED["c2"]}
    return [_settled(ENGINEER, {}, forged), _settled(MASTER, {}, RULED), _settled(ENGINEER, RULED, RULED)] == [
        ([ENGINEER, ENGINEER], []),
        ([MASTER, MASTER], ["c1", "c2"]),
        ([MASTER, MASTER], ["c1", "c2"]),
    ]


def _settled(
    writer: str, held: dict[str, dict[str, str]], sent: dict[str, dict[str, str]]
) -> tuple[list[str], list[str]]:
    """The authors on the thread and the ids that rule, once ``writer`` sent the comments and the swarm published them."""
    op_context_typed.importable()
    from scripts.swarm import trace_plan
    from scripts.swarm_ledger import ledger_tasks

    task: dict[str, Any] = {"id": "probe", "state": "pr", "comments": [], "pending_comments": deepcopy(held)}
    doc: dict[str, Any] = {"phases": [], "tasks": [task]}
    ctx = MagicMock(at=1, slug="probe", meta={"members": {}}, refused=[])
    for by, comments in ((writer, sent), ("swarm", {})):
        op = {"op": "task_update", "id": by, "by": by, "item": "tasks/probe", "fields": {"pending_comments": comments}}
        ledger_tasks.apply(doc, op, ctx)
    ruling = [*trace_plan.rulings(task), *trace_plan.coverage_rulings(task)]
    return [comment["by"] for comment in task["comments"]], [comment["id"] for comment in ruling]
