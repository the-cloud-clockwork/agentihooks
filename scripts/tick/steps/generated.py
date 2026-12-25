"""The generated task cleanup: scope out open unclaimed work nobody waits for any more, the plan tasks once queued for
thin tasks and the documentation of a source task that left the scope."""

from collections.abc import Callable
from itertools import islice, takewhile
from typing import Any

from scripts.swarm.ledger_client import LedgerRefused
from scripts.tick import registry, view
from scripts.tick.deadline import Deadline
from scripts.tick.ports.contracts import Ledger
from scripts.tick.ports.tools import Tools
from scripts.tick.step import Lane
from scripts.tick.steps import CallStep, hook_domains

Get = Callable[[str], Any]
SENDER = "swarm"
BATCH = 50
UNPLANNED = "thin tasks no longer wait for a plan"
SOURCELESS = "the source task is out of scope"


def _generated_task_cleanup(tick: Any, get: Get) -> list[str]:
    tools: Tools = get("tools")
    deadline: Deadline = get("deadline")
    held = view.current()
    tasks: list[dict[str, Any]] = held.tasks if held is not None else get("doc")["tasks"]
    index = {task["id"]: task for task in tasks}
    reasons = {task["id"]: reason for task in tasks if (reason := _obsolete(task, index))}
    selected = takewhile(lambda _: not deadline.expired, islice(reasons.items(), BATCH))
    return [_scope_obsolete(tools.ledger, deadline, tid, reason) for tid, reason in selected]


def _obsolete(task: dict[str, Any], index: dict[str, dict[str, Any]]) -> str:
    if task.get("state") != "open" or task.get("claimed_by") or task.get("out_of_scope"):
        return ""
    if task.get("enhances"):
        return UNPLANNED
    if task.get("profile") == "documentation" and task.get("follow_up"):
        sources = task.get("depends_on", [])
        if len(sources) == 1 and index.get(sources[0], {}).get("out_of_scope"):
            return SOURCELESS
    return ""


def _scope_obsolete(ledger: Ledger, deadline: Deadline, tid: str, reason: str) -> str:
    operation = {
        "op": "set",
        "id": f"generated-close-{tid}",
        "by": SENDER,
        "path": f"tasks/{tid}/out_of_scope",
        "value": True,
        "status": reason,
    }
    try:
        ledger.mutate([operation], deadline=deadline)
    except LedgerRefused as exc:
        return f"refused cleanup of {tid}: {exc}"
    return f"scoped out {tid}: {reason}"


registry.register(
    CallStep(
        "generated task cleanup",
        "wrapper phases",
        _generated_task_cleanup,
        needs=frozenset(),
        reads=hook_domains("doc"),
        writes=frozenset(),
        lane=Lane("tick"),
        effects=frozenset({"ledger"}),
        feature="tick-generated-task-cleanup",
    )
)
