"""Claim order of ready tasks: a task of the swarm's fix phase, then rank, then a task resuming earlier work, then a
small task that clears work fast, then critical path depth.

No other phase order is used; ledger order breaks the remaining ties.
"""

from collections.abc import Callable
from typing import Any

from scripts.swarm_ledger import ledger_rank

FIX = "fix"


def deferred(doc: dict[str, Any]) -> set[str]:
    from scripts.swarm import focus_budget, orders

    tasks: list[dict[str, Any]] = doc["tasks"]
    following = {task["id"] for task in tasks if task.get("follow_up")}
    if not following:
        return set()
    stamps = doc.get("_meta", {}).get("stamps", {})
    pinned = {
        task["id"]
        for task in tasks
        if "rank" in task and stamps.get(f"tasks/{task['id']}/rank", {}).get("by") == ledger_rank.OPERATOR
    }
    focused = {
        **doc,
        "freezes": [row for row in doc.get("freezes", []) if row.get("by") == ledger_rank.OPERATOR or row.get("quote")],
    }
    focus, outside = focus_budget.ranks(focused), focus_budget.outside(focused)
    privileged = pinned | orders.stamps(doc).keys() | {task_id for task_id in following if focus[task_id] != outside}
    return following - privileged


def ordered_followups(doc: dict[str, Any]) -> dict[str, int]:
    from scripts.swarm import orders

    following = {task["id"] for task in doc["tasks"] if task.get("follow_up")}
    return {task_id: at for task_id, at in orders.stamps(doc).items() if task_id in following}


def key(
    rows: dict[str, dict[str, Any]], fix_phase: str, doc: dict[str, Any] | None = None
) -> Callable[[dict[str, Any]], tuple[bool, bool, int, int, bool, bool, int]]:
    waiting = _waiting(rows)
    depth = depths(rows)
    context = doc if doc is not None else {"tasks": list(rows.values())}
    back, prioritized = deferred(context), ordered_followups(context)

    def task_key(task: dict[str, Any]) -> tuple[bool, bool, int, int, bool, bool, int]:
        return (
            task["id"] in back,
            not (bool(fix_phase) and task.get("phase") == fix_phase),
            -1 if task["id"] in prioritized else ledger_rank.order(task),
            prioritized.get(task["id"], 0),
            not resumed(task),
            not _fast_clear(task, rows, waiting),
            -depth[task["id"]],
        )

    return task_key


def resumed(task: dict) -> bool:
    return bool(task.get("branch") or task.get("pr_url") or task.get("parked_on") or task.get("awaiting") == FIX)


def depths(rows: dict) -> dict[str, int]:
    waiting, found = _waiting(rows), {}
    for task_id in rows:
        _depth(task_id, waiting, found, frozenset())
    return {task_id: found[task_id] for task_id in rows}


def _depth(task_id, waiting, found, seen):
    if task_id not in found:
        seen = seen | {task_id}
        chains = [_depth(w, waiting, found, seen) + 1 for w in waiting.get(task_id, []) if w not in seen]
        found[task_id] = max(chains, default=0)
    return found[task_id]


def _waiting(rows):
    waiting = {}
    for task in rows.values():
        if _open(task):
            for dep in task.get("depends_on") or []:
                waiting.setdefault(dep, []).append(task["id"])
    return waiting


def _fast_clear(task, rows, waiting):
    return task.get("difficulty") == "S" and (_unblocks(task, rows, waiting) or _last_of_phase(task, rows))


def _unblocks(task, rows, waiting):
    return any(
        all(dep == task["id"] or rows.get(dep, {}).get("state") == "done" for dep in rows[w]["depends_on"])
        for w in waiting.get(task["id"], [])
    )


def _last_of_phase(task, rows):
    phase = task.get("phase")
    return bool(phase) and not any(
        other["id"] != task["id"] and other.get("phase") == phase and _open(other) for other in rows.values()
    )


def _open(task):
    return task.get("state") != "done"
