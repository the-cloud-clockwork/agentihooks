"""Live check that the installed ledger takes a task without a slice into a phase that already holds a single repair
beside its sliced plan, and refuses it in a phase whose tasks all come from the plan. It plays one ledger in memory."""

from typing import Any
from unittest.mock import MagicMock, patch

from scripts.feature_checks import op_context_typed
from scripts.swarm import naming

MASTER = naming.build("master", "a1b2c3", 1)
PLAN = b"## Build\n<!-- slice: first -->\n### First\n"
PLANNED = {"id": "planned", "phase": "p1", "kind": "code", "plan_slice": "first"}
EARLIER = {"id": "earlier", "phase": "p1", "kind": "code"}


def holds() -> bool:
    """Whether the shared phase holds the new task with no slice, and the all plan phase refuses it by its slice."""
    shared, shared_refusals = _added([PLANNED, EARLIER])
    planned, refused = _added([PLANNED])
    return (
        shared == ["planned", "earlier", "repair"]
        and not shared_refusals
        and planned == ["planned"]
        and len(refused) == 1
        and refused[0].startswith("phase p1 has a plan with slice anchors")
        and refused[0].endswith("one of first")
    )


def _added(tasks: list[dict[str, Any]]) -> tuple[list[str], list[str]]:
    """The ledger's task ids and its refusals once a master added a task without a slice beside the given ones."""
    op_context_typed.importable()
    from scripts.swarm_ledger import ledger_artifacts, ledger_tasks

    ref = {"artifact": "https://ledger.invalid/artifacts/probe/plan.md", "lines": "1-3"}
    doc: dict[str, Any] = {
        "phases": [{"id": "p1", "title": "Repairs", "plan_ref": ref}],
        "artifacts": [{"plan": True, "file": {"id": "plan.md"}}],
        "tasks": [dict(task) for task in tasks],
    }
    ctx = MagicMock(at=1, slug="probe", meta={"members": {}}, refused=[])
    op = {
        "op": "task_add",
        "id": "add",
        "by": MASTER,
        "task": "repair",
        "title": "Repair",
        "lane": "eng",
        "phase": "p1",
    }
    with patch.object(ledger_artifacts, "read", return_value=PLAN):
        ledger_tasks.apply(doc, op, ctx)
    return [task["id"] for task in doc["tasks"]], ctx.refused
