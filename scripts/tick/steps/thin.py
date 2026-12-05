"""The thin task pass: queue one planner enhancement task for each open engineer or ci task whose text is too thin
to build from, mark the task as needing enhancement in the same ledger write and tell the master once. A thin task with
no phase first gets, in that write, a manual planning phase of its own that holds it and its enhancement task."""

from collections.abc import Callable
from itertools import islice, takewhile
from typing import Any

from scripts.swarm import freeze, thin_task
from scripts.swarm.ledger_client import LedgerRefused
from scripts.swarm_ledger import ledger_comments
from scripts.swarm_ledger.repository import hierarchy
from scripts.swarm_ledger.repository.live_rows import ancestry
from scripts.tick import registry, view
from scripts.tick.deadline import Deadline
from scripts.tick.ports.contracts import Ledger
from scripts.tick.ports.tools import Tools
from scripts.tick.step import Lane
from scripts.tick.steps import CallStep, hook_domains

Get = Callable[[str], Any]
SENDER = "swarm"
LANES = ("eng", "ci")
NEEDED = {"enhancement": "needed"}
TITLE = "Plan a thin task before an engineer claims it"
DISTINCT = "Each thin task gets its own enhancement plan task, keyed by the task it enhances."
OWN = "Each thin task with no phase gets a phase of its own for its enhancement plan."
HOLDS = "Holds task {} and its enhancement plan, so the planner publishes that plan into this phase."


def _thin_task_pass(tick: Any, get: Get) -> list[str]:
    """Scope out obsolete generated work, then queue thin task enhancements until the step deadline."""
    tools: Tools = get("tools")
    deadline: Deadline = get("deadline")
    doc: dict[str, Any] = get("doc")
    held = view.current()
    tasks: list[dict[str, Any]] = held.tasks if held is not None else doc["tasks"]
    ids = {task["id"] for task in tasks}
    lines = withdraw_frozen(tasks, unfrozen(doc), tools.ledger, deadline)
    generated = [task for task in tasks if task.get("enhances") or task.get("profile") == "documentation"]
    if generated:
        cleaned, tasks = _cleanup(generated, tasks, tools.ledger, deadline)
        lines += cleaned
    queued: list[str] = []
    for task in takewhile(lambda _: not deadline.expired, filter(unfrozen(doc), filter(unchecked, tasks))):
        if problems := thin_task.thin({"description": "", **task}):
            line, marked = enhance(tools.ledger, deadline, task, problems, ids)
            lines.append(line)
            queued += [task["id"]] if marked else []
    if queued:
        get("inbox").send(SENDER, f"master@{get('slug')}", _told(queued), fyi=True)
    return lines


def _obsolete(task: dict[str, Any], index: dict[str, dict[str, Any]]) -> str:
    if task.get("state") != "open" or task.get("claimed_by") or task.get("out_of_scope"):
        return ""
    if target_id := task.get("enhances"):
        target = index.get(target_id, {})
        if target.get("out_of_scope"):
            return "the target task is out of scope"
        if target.get("state") == "done":
            return "the target task is done"
    if task.get("profile") == "documentation" and task.get("follow_up"):
        sources = task.get("depends_on", [])
        if len(sources) == 1 and index.get(sources[0], {}).get("out_of_scope"):
            return "the source task is out of scope"
    return ""


def _cleanup(
    generated: list[dict[str, Any]], tasks: list[dict[str, Any]], ledger: Ledger, deadline: Deadline
) -> tuple[list[str], list[dict[str, Any]]]:
    index = {task["id"]: task for task in tasks}
    reasons = {task["id"]: reason for task in generated if (reason := _obsolete(task, index))}
    selected = takewhile(lambda _: not deadline.expired, islice(reasons.items(), 50))
    lines = [_scope_obsolete(ledger, deadline, tid, reason) for tid, reason in selected]
    return lines, [task for task in tasks if task["id"] not in reasons]


def _scope_obsolete(ledger: Ledger, deadline: Deadline, tid: str, reason: str) -> str:
    operation = {
        "op": "set",
        "id": f"thin-close-{tid}",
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


def withdraw_frozen(
    tasks: list[dict[str, Any]],
    available: Callable[[dict[str, Any]], bool],
    ledger: Ledger,
    deadline: Deadline,
) -> list[str]:
    rows = {task["id"]: task for task in tasks}
    linked = {
        plan["enhances"]
        for plan in tasks
        if plan.get("enhances") in rows
        and not plan.get("out_of_scope")
        and not plan.get("done")
        and plan.get("state") != "done"
        and not rows[plan["enhances"]].get("done")
        and rows[plan["enhances"]].get("state") != "done"
        and not available(rows[plan["enhances"]])
    }
    lines: list[str] = []
    for target in takewhile(lambda _: not deadline.expired, islice(sorted(linked), 50)):
        operation = {"op": "task_grade", "id": f"thin-withdraw-{target}", "by": SENDER, "item": f"tasks/{target}"}
        try:
            ledger.mutate([operation], deadline=deadline)
        except LedgerRefused as exc:
            lines.append(f"refused frozen enhancement withdrawal for {target}: {exc}")
        else:
            lines.append(f"checked frozen enhancement planning for {target}")
    return lines


def unfrozen(doc: dict[str, Any]) -> Callable[[dict[str, Any]], bool]:
    """Return the check that no freeze record of the ledger ``doc`` holds a task, as the swarm freeze check reads it
    over the ledger hierarchy projected once for the pass."""
    records: list[dict[str, Any]] = doc.get("freezes") or []
    graph: dict[str, Any] = hierarchy.project(doc)[0]  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    return lambda task: not freeze.frozen(task, records, ancestry(task, graph))


def unchecked(task: dict[str, Any]) -> bool:
    """Return whether ``task`` is an open, in scope engineer or ci task, a missing lane reading as engineer, that no
    thin check has marked and that carries no pull request link or branch of earlier work."""
    in_lane = task.get("lane", "eng") in LANES and not task.get("out_of_scope")
    fresh = not (task.get("pr_url") or task.get("branch"))
    return task.get("state") == "open" and in_lane and fresh and not task.get("enhancement")


def enhance(
    ledger: Ledger, deadline: Deadline, task: dict[str, Any], problems: list[str], ids: set[str]
) -> tuple[str, bool]:
    """Add the enhancement task of the thin ``task`` unless ``ids`` holds it and mark the task as needing enhancement,
    both in one ledger write; return the action line and whether the write landed."""
    tid, enhancement = task["id"], thin_task.ENHANCE.format(task["id"])
    added = [] if enhancement in ids else _additions(task, problems, enhancement)
    try:
        ledger.mutate([*added, _marking(task)], deadline=deadline)
    except LedgerRefused as exc:
        return f"refused the enhancement of {tid}: {exc}", False
    return f"queued {enhancement} for thin task {tid}", True


def _additions(task: dict[str, Any], problems: list[str], enhancement: str) -> list[dict[str, object]]:
    """Return the operations that add the ``enhancement`` task of ``task`` in its phase; a task with no phase first
    gets a manual planning phase of its own, named like its enhancement task, and moves into it."""
    phase = task.get("phase")
    if phase:
        return [_addition(task, problems, phase)]
    return [_own_phase(task, enhancement), _move(task, enhancement), _addition(task, problems, enhancement)]


def _own_phase(task: dict[str, Any], phase: str) -> dict[str, object]:
    """Return the add operation of the manual planning ``phase`` that holds ``task`` and its enhancement task."""
    return {
        "op": "phase_add",
        "id": f"thin-phase-{task['id']}",
        "by": SENDER,
        "phase": phase,
        "title": _title(task),
        "description": HOLDS.format(task["id"]),
        "planning": "manual",
        "not_duplicate": OWN,
    }


def _move(task: dict[str, Any], phase: str) -> dict[str, object]:
    """Return the update operation that moves ``task`` into ``phase``."""
    return {
        "op": "task_update",
        "id": f"thin-move-{task['id']}",
        "by": SENDER,
        "item": f"tasks/{task['id']}",
        "fields": {"phase": phase},
    }


def _marking(task: dict[str, Any]) -> dict[str, object]:
    """Return the enhancement operation guarded by the task's observed enhancement."""
    tid = task["id"]
    return {
        "op": "task_enhancement",
        "id": f"thin-mark-{tid}",
        "by": SENDER,
        "item": f"tasks/{tid}",
        "expected": task.get("enhancement"),
        **NEEDED,
    }


def _addition(task: dict[str, Any], problems: list[str], phase: str) -> dict[str, object]:
    """Return the task add operation of the plan lane task that enhances ``task``, in ``phase``."""
    return {
        "op": "task_add",
        "id": f"thin-add-{task['id']}",
        "by": SENDER,
        "task": thin_task.ENHANCE.format(task["id"]),
        "title": _title(task),
        "lane": "plan",
        "kind": "plan",
        "phase": phase,
        "description": _brief(task, problems),
        "enhances": task["id"],
        "not_duplicate": DISTINCT,
    }


def _title(task: dict[str, Any]) -> str:
    """Return the enhancement task title naming the target's title, or the plain title when the target has none or
    the ledger would refuse the named one."""
    title = task.get("title")
    named = f"Plan the thin task {title}"
    return named if title and not ledger_comments.problems(named, "item") else TITLE


def _brief(task: dict[str, Any], problems: list[str]) -> str:
    """Return the enhancement task description: the rules ``task`` fails and its current description."""
    return " ".join(
        [
            f"Write a full plan section for task {task['id']} before an engineer claims it.",
            "It fails these rules:",
            *problems,
            "Its current description:",
            task.get("description") or "none.",
        ]
    )


def _told(queued: list[str]) -> str:
    """Return the master notice naming each enhancement task this pass queued."""
    names = ", ".join(thin_task.ENHANCE.format(tid) for tid in queued)
    return (
        f"For your information: the thin task check queued {names} for a planner; "
        "each enhanced task is held from engineer and ci claims until its plan closes."
    )


registry.register(
    CallStep(
        "thin task pass",
        "wrapper phases",
        _thin_task_pass,
        needs=frozenset(),
        reads=hook_domains("doc"),
        writes=frozenset(),
        lane=Lane("tick"),
        effects=frozenset({"inbox", "ledger"}),
        feature="tick-thin-task-pass",
    )
)
