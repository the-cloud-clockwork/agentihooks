"""Whether an ordered focus on the ledger holds an open task back from a claim, and the drain notice naming it."""

import operator
from collections.abc import Callable, Iterable
from typing import Any

from scripts.doctor import loop, priming
from scripts.swarm import notice_text, swarm_lanes
from scripts.swarm.ledger_client import pass_state
from scripts.swarm.store import RedisStore, SwarmConfig, SwarmError
from scripts.swarm_ledger.repository import hierarchy
from scripts.swarm_ledger.repository.live_rows import SELECTORS, ancestry
from scripts.swarm_ledger.repository.live_rows import covers as covers

DRAINED = "The swarm has no task left to start"
WATCHED = "watched_focus"
OPERATOR = "operator"


UNCACHED = object()


def held(
    task: dict[str, Any], doc: dict[str, Any], graph: dict[str, Any], fix_phase: str, admitted_queue: Any = UNCACHED
) -> bool:
    """An ordered focus with open work elsewhere in the task's swarm lane, or any in the watched swarm, keeps a claim
    off the open task.

    admitted_queue carries a result of ``admitted(doc, graph)`` a caller already computed for this doc and
    graph, such as one checking every task in one pass, so repeated calls do not each pay to revalidate it.
    """
    if task.get("state") != "open":
        return False
    return unfocused(task, doc, graph, fix_phase, admitted_queue) or outside_watched(task, doc, fix_phase)


def ordered(record: dict[str, Any]) -> bool:
    """Whether the operator wrote the record himself or it carries his words."""
    return record.get("by") == OPERATOR or bool(record.get("quote"))


claim_gate = held


def outside_watched(task: dict, doc: dict, fix_phase: str) -> bool:
    return bool(doc.get(WATCHED)) and not exempt(task, fix_phase)


def watched(slug: str, store: RedisStore, ledger: Any, doc: dict[str, Any]) -> dict[str, Any]:
    peer = store.peer(slug) if fix_phase(store.config(slug)) else ""
    if not peer:
        return doc
    try:
        peer_doc = pass_state(ledger, peer)
    except SwarmError:
        return doc
    freezes: list[dict[str, Any]] = peer_doc.get("freezes") or []
    focus = [r["target"] for r in freezes if r["verb"] == "focus" and ordered(r)]
    return {**doc, WATCHED: [f"the focus on {_named(peer_doc, target)} in the watched swarm" for target in focus]}


def _covered(records: list[dict[str, Any]], task: dict[str, Any], chain: list[str]) -> bool:
    nodes, selectors = _targets(records)
    return not nodes.isdisjoint(chain) or any(SELECTORS[selector](task) == value for selector, value in selectors)


_TARGETS: list[Any] = []


def _targets(records: list[dict[str, Any]]) -> tuple[frozenset[str], tuple[tuple[str, str], ...]]:
    """The node targets and the lane or kind selector pairs of the focus records, indexed once per list."""
    if _TARGETS and _TARGETS[0] is records and _TARGETS[1] == len(records):
        return _TARGETS[2]
    targets = [record["target"] for record in records]
    selected = [target for target in targets if _selects(target)]
    pairs = tuple((selector, value) for selector, _, value in (target.partition(":") for target in selected))
    found = frozenset(targets) - frozenset(selected), pairs
    _TARGETS[:] = [records, len(records), found]
    return found


def _selects(target: str) -> bool:
    selector, _, value = target.partition(":")
    return selector in SELECTORS and bool(value)


def unfocused(
    task: dict[str, Any], doc: dict[str, Any], graph: dict[str, Any], fix_phase: str, admitted_queue: Any = UNCACHED
) -> bool:
    queue = admitted(doc, graph) if admitted_queue is UNCACHED else admitted_queue
    return queue is not None and queue.bars(task["id"]) and not _fix(task, fix_phase)


class Admitted(frozenset[str]):
    """The admitted task ids, with the swarm lane each unfinished task works in and the lanes where an ordered focus
    covers open work."""

    lanes: dict[str, int]
    closed: frozenset[int]

    def __new__(cls, ids: Iterable[str], lanes: dict[str, int], closed: Iterable[int]) -> "Admitted":
        found = super().__new__(cls, ids)
        found.lanes, found.closed = lanes, frozenset(closed)
        return found

    def bars(self, task_id: str) -> bool:
        """Whether the focus holds the task: it is not admitted and works in a closed lane or in no known one."""
        return task_id not in self and self.lanes.get(task_id) in {None, *self.closed}


_ADMITTED: list[Any] = []


def admitted(doc: dict[str, Any], graph: dict[str, Any]) -> Admitted | None:
    """The open focused tasks and every task they wait on, once per ledger view; None while no ordered focus has open
    work, so a focus without the operator's hand or words admits its tasks and never holds another."""
    tasks: list[dict[str, Any]] = doc.get("tasks") or []
    key = (doc, tasks, doc.get("freezes"), graph)
    states = [task.get("state") for task in tasks]
    if _ADMITTED and _ADMITTED[1] == states and all(map(operator.is_, _ADMITTED[0], key)):
        return _ADMITTED[2]
    found = _admit(doc, graph)
    _ADMITTED[:] = [key, states, found]
    return found


def _admit(doc: dict[str, Any], graph: dict[str, Any]) -> Admitted | None:
    records: list[dict[str, Any]] = [r for r in doc.get("freezes") or [] if r["verb"] == "focus"]
    tasks: list[dict[str, Any]] = doc.get("tasks") or []
    his = [record for record in records if ordered(record)]
    covered = [task["id"] for task in tasks if _open_focus(task, his, graph)]
    if not covered:
        return None
    rows = {task["id"]: task for task in tasks}
    waits_on = _waits(doc, tasks)
    queue = [task["id"] for task in tasks if _open_focus(task, records, graph)]
    seen: set[str] = set()
    for task_id in queue:
        _reach(task_id, rows, set(), waits_on, seen)
    phases = {rows[task_id].get("phase") for task_id in queue} - {None}
    lanes = swarm_lanes.work_lanes(doc)
    return Admitted(seen | _planning(tasks, phases), lanes, {lanes[task_id] for task_id in covered})


def _planning(tasks: list[dict[str, Any]], phases: set[Any]) -> set[str]:
    """The plan lane tasks of the phases that hold open focused work."""
    return {task["id"] for task in tasks if task.get("lane") == "plan" and task.get("phase") in phases}


def _reach(
    task_id: str,
    rows: dict[str, dict[str, Any]],
    cold: set[str],
    waits_on: Callable[[dict[str, Any]], list[str]],
    seen: set[str],
) -> None:
    """Add the task and everything it waits on, short of frozen work, to the admitted set."""
    if task_id in seen or task_id in cold:
        return
    seen.add(task_id)
    for dep in waits_on(rows.get(task_id) or {}):
        _reach(dep, rows, cold, waits_on, seen)


def _waits(doc: dict[str, Any], tasks: list[dict[str, Any]]) -> Callable[[dict[str, Any]], list[str]]:
    """What a task waits on: its dependencies, the tasks it is parked on and every task of each phase its phase
    waits on."""
    phases: list[dict[str, Any]] = doc.get("phases") or []
    after: dict[str | None, list[str]] = {p["id"]: p.get("depends_on") or [] for p in phases}
    members: dict[str | None, list[str]] = {}
    for task in tasks:
        members.setdefault(task.get("phase"), []).append(task["id"])

    def waits_on(row: dict[str, Any]) -> list[str]:
        named: list[str] = [*(row.get("depends_on") or []), *(row.get("parked_on") or [])]
        return named + [member for phase in after.get(row.get("phase"), []) for member in members.get(phase, [])]

    return waits_on


def waits(doc: dict[str, Any]) -> Callable[[dict[str, Any]], list[str]]:
    """What a task of the ledger waits on, as the focus queue reads it."""
    return _waits(doc, doc.get("tasks") or [])


def reached(
    seeds: Iterable[str],
    rows: dict[str, dict[str, Any]],
    cold: set[str],
    next_of: Callable[[dict[str, Any]], list[str]],
) -> set[str]:
    """Every id a walk from the seeds meets along next_of, the seeds included, short of the cold ones."""
    seen: set[str] = set()
    for seed in seeds:
        _reach(seed, rows, cold, next_of, seen)
    return seen


def _open_focus(task: dict[str, Any], records: list[dict[str, Any]], graph: dict[str, Any]) -> bool:
    if task.get("state") == "done" or task.get("out_of_scope"):
        return False
    return _covered(records, task, ancestry(task, graph))


def exempt(task: dict[str, Any], fix_phase: str) -> bool:
    return task.get("rank") == "urgent" or _fix(task, fix_phase)


def _fix(task: dict[str, Any], fix_phase: str) -> bool:
    return bool(fix_phase) and task.get("phase") == fix_phase


def marks(doc: dict[str, Any], graph: dict[str, Any], fix: str, watched: bool) -> dict[str, list[str]]:
    """The nodes a focus holds back, for the page."""
    records: list[dict[str, Any]] = doc.get("freezes") or []
    focus: list[str] = [r["target"] for r in records if r["verb"] == "focus"]
    rows: list[Any] = doc.get("tasks") or []
    tasks: dict[str, dict[str, Any]] = {f"tasks/{t.get('id')}": t for t in rows if isinstance(t, dict)}
    chains: dict[str, list[str]] = {node: _chain(node, graph, tasks) for node in graph}
    queue = admitted(doc, graph)
    free = _free_nodes(queue, chains)
    held: list[str] = []
    for node in chains:
        task = tasks.get(node)
        if task is None:
            hold = queue is not None and node not in free and not any(_reaches(t, node, chains) for t in focus)
        else:
            hold = task.get("state") == "open" and (
                unfocused(task, doc, graph, fix, queue) or watched and not exempt(task, fix)
            )
        if hold:
            held.append(node)
    return {"held": held}


def _free_nodes(queue: Admitted | None, chains: dict[str, list[str]]) -> set[str]:
    """Every node above an unfinished task whose swarm lane no focus closes."""
    if queue is None:
        return set()
    free = [f"tasks/{task_id}" for task_id, lane in queue.lanes.items() if lane not in queue.closed]
    return {above for node in free for above in chains.get(node, [])}


def _chain(node: str, graph: dict, tasks: dict, below: tuple = ()) -> list:
    if node in tasks:
        return ancestry(tasks[node], graph)
    chain = [*below, node]
    up = (graph.get(node) or (None, None))[1]
    return _chain(up, graph, tasks, tuple(chain)) if up not in (None, *chain) else chain


def _reaches(target: str, node: str, chains: dict) -> bool:
    return target.partition(":")[0] in SELECTORS or target in chains[node] or node in chains.get(target, ())


def fix_phase(config: SwarmConfig) -> str:
    return loop.FIX_PHASE if config.template == priming.TEMPLATE else ""


def notice(doc: dict[str, Any], tasks: Iterable[dict[str, Any]], phase: str) -> str:
    graph = hierarchy.project(doc)[0]
    waiting = [t for t in tasks if not t.get("out_of_scope") and held(t, doc, graph, phase)]
    if not waiting:
        return DRAINED
    unmet = [t["id"] for t in waiting if unfocused(t, doc, graph, phase)]
    holding = [f"the focus on {_named(doc, target)}" for target in _holding(unmet, doc, graph)]
    if any(outside_watched(t, doc, phase) for t in waiting):
        holding += doc[WATCHED]
    which = "1 open task is" if len(waiting) == 1 else f"{len(waiting)} open tasks are"
    return notice_text.plain(f"The swarm has no task it may start: {which} held by {_joined(holding)}")


def _holding(task_ids: list[str], doc: dict[str, Any], graph: dict[str, Any]) -> list[str]:
    """The targets of the ordered focuses with open work in a swarm lane one of the held tasks works in, or in any lane
    when none of the held tasks works in a known one."""
    queue = admitted(doc, graph)
    if queue is None or not task_ids:
        return []
    lanes = {queue.lanes[task_id] for task_id in task_ids if task_id in queue.lanes} or queue.closed
    working = [task for task in doc["tasks"] if queue.lanes.get(task["id"]) in lanes]
    records = [r for r in doc["freezes"] if r["verb"] == "focus" and ordered(r)]
    return [r["target"] for r in records if any(_open_focus(task, [r], graph) for task in working)]


def _named(doc: dict, target: str) -> str:
    selector, _, value = target.partition(":")
    if selector == "lane":
        return f"the {value} lane"
    if selector == "kind":
        return f"{value} tasks"
    collection, _, item_id = target.partition("/")
    item = next((i for i in doc.get(collection) or [] if i.get("id") == item_id), {})
    return f"{hierarchy.KINDS.get(collection, collection)} {item.get('title') or item_id}"


def _joined(parts: list) -> str:
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]
