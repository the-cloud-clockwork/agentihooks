"""Claim order of ready tasks: a task of the swarm's fix phase, then rank, then a task resuming earlier work, then a
small task that clears work fast, then critical path depth.

No other phase order is used; ledger order breaks the remaining ties.
"""

from collections.abc import Callable
from typing import Any, NamedTuple

from scripts.swarm_ledger import ledger_rank

FIX = "fix"


PREFERRED, ORDERED, REST, FOLLOWUP = range(4)
PriorityKey = tuple[bool, tuple[int, ...], int]


class Priority(NamedTuple):
    """The focus rank of each task, the rank of a task no focus covers, and the one function that gives a task its
    class with the keys that order it inside that class: preferred, then operator ordered, then the rest, then the
    follow ups no operator order, pin or backed focus lifts."""

    focus: dict[str, int]
    unfocused: int
    band: Callable[[dict[str, Any]], tuple[int, ...]]

    def key(self, task: dict[str, Any]) -> PriorityKey:
        task_id = task["id"]
        return self.focus[task_id] == self.unfocused, self.band(task), self.focus[task_id]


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


def priority(
    doc: dict[str, Any],
    rank: Callable[[dict[str, Any]], int] | None = None,
    focus: dict[str, int] | None = None,
    back: set[str] | None = None,
) -> Priority:
    from scripts.swarm import focus_budget, orders

    rank_of = ledger_rank.order if rank is None else rank
    delayed = deferred(doc) if back is None else back
    ranks = focus_budget.ranks(doc) if focus is None else focus
    outside = focus_budget.outside(doc)
    ranks = {task_id: outside if task_id in delayed else value for task_id, value in ranks.items()}
    stamped = orders.stamps(doc)

    def band(task: dict[str, Any]) -> tuple[int, ...]:
        task_rank = rank_of(task)
        if task["id"] in delayed:
            return FOLLOWUP, task_rank
        if ranks[task["id"]] != outside or task.get("rank") == "urgent" or task_rank < 0:
            return PREFERRED, task_rank
        at = stamped.get(task["id"])
        return (REST, task_rank) if at is None else (ORDERED, at, task_rank)

    return Priority(ranks, outside, band)


def key(
    rows: dict[str, dict[str, Any]], fix_phase: str, doc: dict[str, Any] | None = None
) -> Callable[[dict[str, Any]], tuple[bool, bool, PriorityKey, bool, bool, int]]:
    waiting = _waiting(rows)
    depth = depths(rows)
    context = doc if doc is not None else {"tasks": list(rows.values())}
    ranking = priority(context)

    def task_key(task: dict[str, Any]) -> tuple[bool, bool, PriorityKey, bool, bool, int]:
        return (
            ranking.band(task)[0] == FOLLOWUP,
            not (bool(fix_phase) and task.get("phase") == fix_phase),
            ranking.key(task),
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
