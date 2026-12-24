import sys
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from scripts.swarm_ledger import ledger_kinds
from scripts.swarm_ledger.repository import hierarchy

CLOSED = ("done",)
Row = dict[str, Any]


def _lane(task: Row) -> object:
    return task.get("lane")


def _kind(task: Row) -> object:
    return ledger_kinds.kind(task)  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]


SELECTORS: dict[str, Callable[[Row], object]] = {"lane": _lane, "kind": _kind}
SCOPE_PATHS = ("freezes", "phases", "slices", "plans")
FROZEN_IDS = "frozen_ids"
TASK_LINKS = ("phase", "slice", "merged_into")


@dataclass(frozen=True)
class Scope:
    closed: bool = False
    frozen: bool = False


@dataclass(frozen=True)
class Answer:
    rows: list[dict[str, Any]]
    frozen_ids: list[str]
    sources: list[int]


def ancestry(task: dict[str, Any], graph: dict[str, Any]) -> list[str]:
    chain = [f"tasks/{task['id']}"]
    roots: list[str | None] = [hierarchy.parent("tasks", task)]  # pyright: ignore[reportUnknownMemberType]
    if task.get("merged_into"):
        roots.append(f"tasks/{task['merged_into']}")
    for up in roots:
        for _ in range(hierarchy.CHAIN - 1):
            if not up or up in chain:
                break
            chain.append(up)
            up = (graph.get(up) or (None, None))[1]
    return chain


def covers(target: str, task: dict[str, Any], chain: list[str]) -> bool:
    selector, _, value = target.partition(":")
    if selector in SELECTORS and value:
        return SELECTORS[selector](task) == value
    return target in chain


def reshapes(path: list[Any]) -> bool:
    if path[:1] == ["tasks"]:
        return len(path) >= 3 and path[2] in TASK_LINKS
    if not path or path[0] not in SCOPE_PATHS:
        return False
    return path[0] != "phases" or len(path) < 3 or path[2] == "plan"


def targets(records: list[dict[str, Any]], verb: str) -> tuple[set[str], list[str]]:
    named = [record["target"] for record in records if record.get("verb") == verb]
    selectors = [target for target in named if target.partition(":")[0] in SELECTORS and target.partition(":")[2]]
    return set(named) - set(selectors), selectors


def nearest(targets: tuple[set[str], list[str]], task: dict[str, Any], chain: list[str]) -> int:
    nodes, selectors = targets
    level = next((index for index, node in enumerate(chain) if node in nodes), sys.maxsize)
    pairs = (target.partition(":") for target in selectors)
    if level == sys.maxsize and any(SELECTORS[selector](task) == value for selector, _, value in pairs):
        return len(chain)
    return level


def focus_ranks(doc: dict[str, Any]) -> dict[str, int | None]:
    """How near the closest focus covering each task sits on its chain, None for a task no focus covers."""
    records: list[dict[str, Any]] = doc.get("freezes") or []
    tasks: list[Row] = doc.get("tasks") or []
    focuses = targets(records, "focus")
    if not any(focuses):
        return {task["id"]: None for task in tasks}
    graph: dict[str, Any] = hierarchy.project(doc)[0]  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    found: dict[str, int | None] = {}
    for task in tasks:
        focus = nearest(focuses, task, ancestry(task, graph))
        found[task["id"]] = None if focus == sys.maxsize else focus
    return found


def answer(doc: dict[str, Any], scope: Scope) -> Answer:
    """The task rows the scope asks for. No row is frozen, and hives of an earlier release still read that field."""
    ranks = focus_ranks(doc)
    tasks: list[Row] = doc.get("tasks") or []
    kept = [(at, task) for at, task in enumerate(tasks) if scope.closed or task.get("state") not in CLOSED]
    rows = [{**task, "frozen": False, "focus_rank": ranks[task["id"]]} for _, task in kept]
    return Answer(rows, [], [at for at, _ in kept])
