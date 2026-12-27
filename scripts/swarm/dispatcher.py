"""The dispatcher's tick step: the claim queue by critical path and work unblocked, and the priority sweep.

Each tick it orders every claimable task in focus, leaves included, by the longest open dependency chain behind it, then
the open work it unblocks, the bottleneck lane, focus order, operator order time and ledger position. A follow up no
operator order, rank pin or backed focus lifts orders behind every band. A rank the master or the swarm set is a
default it reorders; only an operator rank, set by him or relayed with his quoted words, and an urgent rank, whoever
set it, order ahead of that queue, and an operator rank or a low rank the swarm set on work it generated, such as
documentation tasks, or a generated documentation task left unranked, orders behind it; that low work never leads the head, the chain guard or a proposal.
At delegate and full the tick claims from this queue, resumed work first within a rank band and clear territory before
overlapping, and the dispatcher writes no rank: it comments on a task only when the task enters the head of its lane's
queue, as many tasks as the lane has seats among those that unblock work or carry an operator rank, or leaves it while
still open; a lane with no seats keeps its head until seats return. When a task on the critical chain of the work no
focus holds merges, its claimable successor heads the queue ahead of every band and takes the next free seat
in its lane, and the dispatcher reports the seconds from that merge to the claim on the task. With ready work in more
than one numbered swarm lane this order holds inside each of them: urgent tasks go first, then each next task comes from
the swarm lane furthest under its share of the live worker agents, as the hub offers them. Below delegate it proposes
each raise to the master. Every action is a gate log row, a dispatch metrics row naming its rule and a comment on the
task.
"""

import json
import math
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from functools import partial
from typing import Any

from scripts.gates import log as gate_log
from scripts.inbox.store import InboxStore
from scripts.swarm import (
    bottleneck,
    capacity,
    claim_order,
    freeze,
    metrics_outbox,
    orders,
    plan_cap_floor,
    priority_sweep,
    swarm_lanes,
    timing,
)
from scripts.swarm.ledger_events import Mail
from scripts.swarm.store import SwarmConfig, SwarmError
from scripts.swarm_ledger import ledger_rank
from scripts.swarm_ledger.repository import hierarchy

AUTHOR = "dispatcher"
SWARM = "swarm"
APPLIES = ("delegate", "full")
TOP = 3
HEAD = "dispatch-head"
LANES = {"engineering": "eng", "ci": "ci"}
LEVERAGE, QUEUE, PRIORITIES = "leverage-rank", "queue-head", "priority-sweep"
CHAIN = "chain-guard"
GUARD = -1
WINDOW = (None, "high", "urgent")
UNCOMMENTED = "; the ledger did not take its comment"
TABLE = metrics_outbox.Table("dispatch_actions", (("rule", "String"), ("mode", "String"), ("action", "String")))
ENTERED = "The dispatcher put this task at the head of the {lane} claim queue: {why}."
LEFT = "The dispatcher moved this task out of the head of the {lane} claim queue: {why}."
LEADS = "it leads a chain of {chain} and unblocks {work}"
OPERATOR_RANK = "the operator ranked it {rank}"
URGENT_RANK = "it is ranked urgent"
OUTRANKED = "it was outranked by {ahead} in focus with longer chains, more unblocked work or an operator rank"
ENTER = (ENTERED, "put task {} at the head of")
LEAVE = (LEFT, "moved task {} out of the head of")
ENTERS, LEAVES, PROPOSES = "enter", "leave", "propose"
UNREADY = "it is no longer a claimable task in focus"
IDLE = "it unblocks no open work"
PROPOSED = "The dispatcher proposed high rank for this task to the master because it unblocks {work}."
PROPOSE = (
    "The dispatcher proposes rank high for task {task} titled {title}: it unblocks {work}. If the operator agrees, "
    "apply it with agentihooks ledger --slug {slug} --as <your name> task set {task} rank=high."
)


@dataclass(frozen=True)
class Action:
    rule: str
    mode: str
    text: str
    task: dict


def leverage(doc: dict) -> dict[str, int]:
    waiters = _waiters(doc)
    return {task_id: len(_downstream(task_id, waiters)) for task_id in waiters}


def chains(doc: dict) -> dict[str, int]:
    waiters, found = _waiters(doc), {}
    reach = {task_id: _downstream(task_id, waiters) for task_id in waiters}
    for task_id in sorted(waiters, key=lambda t: len(reach[t])):
        # A dependency loop counts as one block of its size: the longest simple path through it is NP-hard.
        loop = {task_id} | {w for w in reach[task_id] if task_id in reach[w]}
        after = {w for member in loop for w in waiters[member]} - loop
        found.update(dict.fromkeys(loop, len(loop) - 1 + max((found[w] + 1 for w in after), default=0)))
    return {task_id: found[task_id] for task_id in waiters}


def _waiters(doc):
    tasks = {t["id"]: t for t in doc["tasks"] if _open(t)}
    nodes, edges = hierarchy.project(doc)
    under = {}
    for task_id in tasks:
        for node in _lineage(f"tasks/{task_id}", nodes):
            under.setdefault(node, set()).add(task_id)
    required = {}
    for node, needed in edges:
        required.setdefault(node, set()).add(needed)
    waiters = {task_id: set() for task_id in tasks}
    for task_id in tasks:
        for node in _lineage(f"tasks/{task_id}", nodes):
            for needed in required.get(node, ()):
                for blocker in under.get(needed, ()):
                    waiters[blocker].add(task_id)
    return waiters


def ordered(doc: dict, named: str, scores: dict, caps: dict | None = None, weight: int = 50) -> list[str]:
    lane, depth, focus = LANES.get(named), chains(doc), _focus_order(doc, caps, weight)
    stamped = orders.stamps(doc)
    position = {t["id"]: index for index, t in enumerate(doc["tasks"])}
    rows = [t for t in doc["tasks"] if t["id"] in depth and t.get("state") == "open" and not t.get("merged_into")]
    return [
        t["id"]
        for t in sorted(
            rows,
            key=lambda t: (
                -depth[t["id"]],
                -scores.get(t["id"], 0),
                t.get("lane") != lane,
                focus[t["id"]],
                stamped.get(t["id"], math.inf),
                position[t["id"]],
            ),
        )
    ]


def queue(
    doc: dict,
    fix: str,
    caps: dict | None = None,
    weight: int = 50,
    fixed: set[str] | None = None,
    guard: set[str] | None = None,
    back: set[str] | None = None,
) -> list[str]:
    back = claim_order.deferred(doc) if back is None else back
    fixed = _banded(doc, back) if fixed is None else fixed
    guard = guarded(doc, fix, back) if guard is None else guard
    known = {t["id"]: t for t in doc["tasks"]}
    lined = ordered(doc, None, leverage(doc), caps, weight)
    return sorted(lined, key=lambda task_id: _band(known[task_id], fixed, guard, back))


def lane_caps(config: SwarmConfig, doc: dict[str, Any] | None = None) -> dict[str, int]:
    """The stored lane caps, the plan cap at least one while the ledger holds an open plan lane task."""
    tasks = (doc or {}).get("tasks", [])
    planning = any(task.get("lane") == "plan" and task.get("state") == "open" for task in tasks)
    return {
        "eng": config.max_eng,
        "ci": config.max_ci,
        "plan": max(config.max_plan, int(planning)),
        "review": config.max_review,
    }


def claim_key(
    config: SwarmConfig, doc: dict[str, Any], held: Iterable[str] = ()
) -> Callable[[dict[str, Any]], tuple[int, int]] | None:
    """The claim order of a task as its band and its place, the live worker agents holding the tasks ``held``. With
    startable tasks in several swarm lanes each one but the urgent is a band of its own, so nothing a reader sorts by
    inside a band outweighs the shares; resumed work then goes first inside the rank band of its own swarm lane."""
    if config.autonomy not in APPLIES:
        return None
    fix = freeze.fix_phase(config)
    back = claim_order.deferred(doc)
    fixed, guard = _banded(doc, back), guarded(doc, fix, back)
    lined = queue(doc, fix, lane_caps(config, doc), config.focus_weight, fixed, guard, back)
    split = swarm_lanes.split(doc, held, config.lane_weights, fix, back)
    startable = _unblocked(doc, fix).intersection(lined) if split.several(lined) else set[str]()
    if not split.several(startable):
        position = {task_id: index for index, task_id in enumerate(lined)}
        return lambda task: (_band(task, fixed, guard, back), position.get(task["id"], len(lined)))
    known = {t["id"]: t for t in doc["tasks"]}
    lined.sort(key=lambda t: (_band(known[t], fixed, guard, back), not claim_order.resumed(known[t])))
    place = {task_id: index for index, task_id in enumerate(_dealt(lined, known, startable, split), start=1)}

    def key(task: dict[str, Any]) -> tuple[int, int]:
        found = place.get(task["id"], len(place) + 1)
        urgent = task.get("rank") == swarm_lanes.URGENT and task["id"] not in back
        return 0 if urgent else found, found

    return key


def _dealt(
    lined: list[str], known: dict[str, dict[str, Any]], startable: set[str], split: swarm_lanes.Split
) -> list[str]:
    """The startable tasks of ``lined`` as the shares of the swarm lanes order them, as the hub offers them, then the
    others, which take no share."""
    dealt = [task["id"] for task in split.deal(known[task_id] for task_id in lined if task_id in startable)]
    return dealt + [task_id for task_id in lined if task_id not in startable]


def _unblocked(doc: dict[str, Any], fix: str) -> set[str]:
    """The tasks no open work and no focus holds back."""
    graph = hierarchy.project(doc)[0]
    admitted = freeze.admitted(doc, graph)
    waiting: set[str] = set().union(*_waiters(doc).values())
    return {
        task["id"]
        for task in doc["tasks"]
        if task["id"] not in waiting and not freeze.claim_gate(task, doc, graph, fix, admitted)
    }


def _merged(task, known):
    return [dep for dep in task.get("depends_on") or [] if known.get(dep, {}).get("state") == "done"]


def guarded(doc: dict, fix: str, back: set[str] | None = None) -> set[str]:
    graph, known, deferred = hierarchy.project(doc)[0], {t["id"]: t for t in doc["tasks"]}, _deferred(doc, back)
    queue = freeze.admitted(doc, graph)
    depth = chains({**doc, "tasks": [t for t in doc["tasks"] if not freeze.claim_gate(t, doc, graph, fix, queue)]})
    longest = depth and max(depth.values())
    return {
        task_id
        for task_id, length in depth.items()
        if length + 1 >= longest and _merged(known[task_id], known) and task_id not in deferred
    }


def _band(task: dict[str, Any], fixed: set[str], guard: set[str], back: set[str]) -> int:
    if task["id"] in back:
        return len(ledger_rank.RANKS)
    if task["id"] in guard:
        return GUARD
    return ledger_rank.order(task) if task["id"] in fixed else ledger_rank.RANKS.index(ledger_rank.DEFAULT)


@dataclass(frozen=True)
class Ranking:
    """A rank pass decided at ``at_ms`` from one read: the saved heads it read, its steps, the heads they land and
    the authorizing inputs it was decided under, empty when the applier need not check them."""

    at_ms: int
    head: str | bytes | None
    steps: list[Callable[[], Action | None]]
    landed: dict[str, list[str]] | None
    inputs: str = ""


@dataclass(frozen=True)
class Gathered:
    """The plain inputs of one rank pass, read in the tick's process: published dependency pairs are None when the
    computation reads them itself."""

    slug: str
    config: SwarmConfig
    doc: dict[str, Any]
    now_ms: int
    head: str | bytes | None
    named: str | None
    capacity: dict[str, Any]
    published: frozenset[tuple[str, str]] | None = None
    held: tuple[str, ...] = ()


def rank_gather(
    slug: str, config: Any, store: Any, doc: dict[str, Any], now_ms: int, resolved: bool = False
) -> Gathered:
    """Read the saved heads, the bottleneck, the capacity decision and the live agents of a rank pass, and when
    ``resolved`` the published dependency pairs too, so the computation reads nothing itself."""
    head = store.redis.get(store.key(slug, HEAD))
    named = timing.timed(bottleneck.read, store, slug).get("bottleneck")
    decision = timing.timed(capacity.read, store, slug)
    held = swarm_lanes.held_tasks(timing.timed(store.agents, slug))
    published = _published(doc, slug) if resolved else None
    return Gathered(slug, config, doc, now_ms, head, named, decision, published, held)


def _rank_record(row: dict[str, Any], fields: tuple[str, ...]) -> dict[str, Any]:
    projected = {key: row[key] for key in fields if key in row}
    for key, field in (("contract", "after_at"), ("ordered", "at"), ("review", "state")):
        if isinstance(projected.get(key), dict):
            projected[key] = {field: projected[key][field]} if field in projected[key] else {}
    return projected


def rank_payload(found: Gathered) -> Gathered:
    task_fields = (
        "id",
        "state",
        "done",
        "out_of_scope",
        "merged_into",
        "depends_on",
        "parked_on",
        "phase",
        "slice",
        "kind",
        "lane",
        "pr_url",
        "awaiting",
        "contract",
        "rank",
        "profile",
        "follow_up",
        "ordered",
        "swarm_lane",
    )
    doc = {key: found.doc[key] for key in ("watched_focus",) if key in found.doc}
    for key, fields in (
        ("tasks", task_fields),
        ("plans", ("id", "depends_on")),
        ("phases", ("id", "plan", "depends_on", "done", "out_of_scope", "ordered", "title", "swarm_lane")),
        ("slices", ("id", "phase", "depends_on")),
        ("freezes", ("target", "verb", "by", "quote")),
    ):
        if key in found.doc:
            doc[key] = [
                row if key == "tasks" and row.get("state") != "done" else _rank_record(row, fields)
                for row in found.doc[key]
            ]
    stamps = found.doc.get("_meta", {}).get("stamps", {})
    doc["_meta"] = {
        "stamps": {
            key: _rank_record(stamp, ("by",))
            for key, stamp in stamps.items()
            if key.startswith("tasks/") and key.endswith("/rank")
        }
    }
    return replace(found, doc=doc)


def _published(doc: dict[str, Any], slug: str) -> frozenset[tuple[str, str]]:
    from scripts.swarm_ledger import ports

    known = {task["id"]: task for task in doc["tasks"]}
    branches = ports.swarm().dependency_branches
    return frozenset(
        (dependency, task["id"])
        for task in doc["tasks"]
        if task.get("state") == "open"
        for dependency in task.get("depends_on") or []
        if known.get(dependency, {}).get("state") in ("claimed", "pr")
        and branches.published(known[dependency], task, slug)
    )


class _Answered:
    """The swarm port with dependency branch reads answered from the published pairs a parent gathered."""

    def __init__(self, published: frozenset[tuple[str, str]], real: Callable[[], Any]) -> None:
        self.dependency_branches = self
        self._published = published
        self._real = real

    def published(self, dependency: dict[str, Any], task: dict[str, Any], slug: str) -> bool:
        return (dependency["id"], task["id"]) in self._published

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real(), name)


def rank_plan(found: Gathered) -> dict[str, Any]:
    """Compute the rank pass of ``found`` as plain data: the heads it lands, None when it only proposes, and its steps
    as (kind, lane, task id, why, work) rows; a worker job, it reads no store, ledger or mail of its own."""
    from scripts.swarm_ledger import ports

    if found.published is None:
        return _plan(found)
    bound = ports.BOUND.get("swarm")
    real = ports.swarm()
    ports.BOUND["swarm"] = _Answered(found.published, lambda: real)
    try:
        return _plan(found)
    finally:
        if bound is None:
            ports.BOUND.pop("swarm")
        else:
            ports.BOUND["swarm"] = bound


def _plan(found: Gathered) -> dict[str, Any]:
    config, doc = found.config, found.doc
    known = {t["id"]: t for t in doc["tasks"]}
    graph, fix = timing.timed(hierarchy.project, doc)[0], freeze.fix_phase(config)
    back = claim_order.deferred(doc)
    deferred = _deferred(doc, back)
    claimable = timing.timed(_claimable, known, doc, graph, fix, deferred, found.slug)
    scores, fixed = timing.timed(leverage, doc), _fixed(doc)
    split = timing.timed(swarm_lanes.split, doc, found.held, config.lane_weights, fix, back)
    if config.autonomy not in APPLIES:
        lined_order = timing.timed(ordered, doc, found.named, scores, lane_caps(config, doc), config.focus_weight)
        lined = [t for t in _dealt(lined_order, known, claimable, split) if t in claimable and scores[t]]
        top = [t for t in lined if t not in fixed or known[t].get("rank") in WINDOW][:TOP]
        raises = [
            (PROPOSES, "", t, "", _work(scores[t]))
            for t in top
            if known[t].get("rank") not in WINDOW[1:] and t not in fixed
        ]
        return {"landed": None, "steps": raises}
    before, banded = timing.timed(_saved_heads, found.head), _banded(doc, back)
    lined_queue = timing.timed(queue, doc, fix, lane_caps(config, doc), config.focus_weight, fixed=banded, back=back)
    leading = [t for t in _dealt(lined_queue, known, claimable, split) if t in claimable and (scores[t] or t in banded)]
    heads = timing.timed(_heads, found.capacity, config, leading, known, before)
    landed = {
        lane: [t for t in before.get(lane, []) if t in head_ids or known.get(t, {}).get("state") == "open"]
        for lane, head_ids in heads.items()
    }
    led = set(leading)
    standing = {task_id: task_id in led for task_id in claimable}
    return {"landed": landed, "steps": timing.timed(_head_steps, doc, before, heads, standing)}


def rank_build(store: Any, ledger: Any, found: Gathered, plan: dict[str, Any]) -> Ranking:
    """Turn the plain rank ``plan`` computed from ``found`` into its steps over the parent's ledger and mail."""
    slug, known = found.slug, {t["id"]: t for t in found.doc["tasks"]}
    inputs = authority(found.config, found.capacity)
    landed: dict[str, list[str]] | None = plan["landed"]
    if landed is None:
        mail = Mail(InboxStore(store.redis), store, slug)
        steps = [
            partial(timing.timed, _propose, slug, ledger, mail, known[t], work) for _, _, t, _, work in plan["steps"]
        ]
        return Ranking(found.now_ms, found.head, steps, None, inputs)
    kinds = {ENTERS: ENTER, LEAVES: LEAVE}
    steps = [
        partial(_head, slug, ledger, lane, known[t], kinds[kind], why, landed)
        for kind, lane, t, why, _ in plan["steps"]
    ]
    return Ranking(found.now_ms, found.head, steps, landed, inputs)


def authority(config: SwarmConfig, decision: dict[str, Any]) -> str:
    """The stored inputs that authorize a rank pass's landing: whether its autonomy applies heads, its focus weight,
    its swarm lane weights, its fix phase, its stored lane caps and its lane seats; the task rows, and the plan cap an
    open plan task raises, are the pass's ledger snapshot and are read afresh by the next pass."""
    return json.dumps(
        {
            "applies": config.autonomy in APPLIES,
            "focus_weight": config.focus_weight,
            "lane_weights": config.lane_weights,
            "fix": freeze.fix_phase(config),
            "caps": lane_caps(config),
            "seats": capacity.caps(decision, config),
        },
        sort_keys=True,
    )


def apply_ranking(slug: str, store: Any, ranking: Ranking) -> list[str]:
    """Take the decided steps, log them and save the heads they landed, returning their actions and log errors."""
    done = []
    try:
        for step in ranking.steps:
            if action := step():
                done.append(action)
    finally:
        errors = timing.timed(log, slug, done, ranking.at_ms)
        if ranking.landed is not None:
            store.redis.set(store.key(slug, HEAD), json.dumps(ranking.landed))
    return [action.text for action in done] + errors


def _claimable(
    known: dict,
    doc: dict,
    graph: dict,
    fix: str,
    deferred: set[str],
    slug: str,
) -> set[str]:
    from scripts.swarm import readiness

    queue = freeze.admitted(doc, graph)
    return {
        task_id
        for task_id, t in known.items()
        if task_id not in deferred and readiness.ready(t, known, doc, graph, fix, admitted_queue=queue, slug=slug)
    }


def _heads(
    decision: dict[str, Any], config: SwarmConfig, lined: list[str], known: dict[str, Any], before: dict[str, list[str]]
) -> dict[str, list[str]]:
    seats = capacity.caps(decision, config, plan_cap_floor.open_plans(known[t] for t in lined))
    return {
        lane: [t for t in lined if known[t].get("lane") == lane][:cap] if cap else before.get(lane, [])
        for lane, cap in seats.items()
    }


def _saved_heads(saved: str | bytes | None) -> dict[str, list[str]]:
    """Return the saved claim queue heads of the head record ``saved``, empty when there is none."""
    return json.loads(saved) if saved else {}


def _head_steps(
    doc: dict[str, Any], before: dict[str, list[str]], heads: dict[str, list[str]], standing: dict[str, bool]
) -> list[tuple[str, str, str, str, str]]:
    known, depth, scores, fixed = {t["id"]: t for t in doc["tasks"]}, chains(doc), leverage(doc), _fixed(doc)
    steps: list[tuple[str, str, str, str, str]] = []
    for lane, head in heads.items():
        earlier = before.get(lane, [])
        why = partial(_left_why, standing, len(head))
        steps += [
            (LEAVES, lane, t, why(t), "") for t in earlier if t not in head and known.get(t, {}).get("state") == "open"
        ]
        steps += [(ENTERS, lane, t, _entered_why(known[t], fixed, depth, scores), "") for t in head if t not in earlier]
    return steps


def _entered_why(task, fixed, depth, scores):
    if task["id"] in fixed:
        return OPERATOR_RANK.format(rank=task["rank"])
    if task.get("rank") == "urgent":
        return URGENT_RANK
    return LEADS.format(chain=_work(depth[task["id"]]), work=_work(scores[task["id"]]))


def _left_why(standing, seats, task_id):
    ahead = "1 claimable task" if seats == 1 else f"{seats} claimable tasks"
    if task_id not in standing:
        return UNREADY
    return OUTRANKED.format(ahead=ahead) if standing[task_id] else IDLE


def _head(slug, ledger, lane, task, kind, why, landed):
    template, moved = kind
    text = f"{moved.format(task['id'])} the {lane} claim queue: {why}"
    action = Action(QUEUE, "apply", text + _comment(slug, ledger, task, template.format(lane=lane, why=why)), task)
    if kind == ENTER:
        landed[lane].append(task["id"])
    else:
        landed[lane].remove(task["id"])
    return action


def _comment(slug, ledger, task, text):
    try:
        timing.timed(ledger.comment, slug, task["id"], text, AUTHOR)
    except SwarmError:
        return UNCOMMENTED
    return ""


def _propose(slug, ledger, mail, task, work):
    text = PROPOSE.format(slug=slug, task=task["id"], title=task["title"], work=work)
    if not mail.send(f"dispatch-rank:{task['id']}", mail.master, text):
        return None
    said = f"proposed rank high for task {task['id']} to the master: it unblocks {work}"
    return Action(LEVERAGE, "propose", said + _comment(slug, ledger, task, PROPOSED.format(work=work)), task)


def priorities(store, slug, doc, ledger, view, now_ms):
    found = priority_sweep.priority_pass(store, slug, doc, ledger, None, view)
    return found + log(slug, [Action(PRIORITIES, "apply", text, {}) for text in found], now_ms)


def log(slug: str, actions: list[Any], now_ms: int) -> list[str]:
    """Write each action's gate log row and dispatch row."""
    from scripts.swarm import metrics

    if not actions:
        return []
    gated = [
        gate_log.Row(now_ms, AUTHOR, action.mode, AUTHOR, action.task.get("id", ""), action.rule, action.text)
        for action in actions
    ]
    rows = [dispatch_row(slug, index, action, now_ms) for index, action in enumerate(actions)]
    for row in gated:
        gate_log.append(slug, row)
    return metrics.record(TABLE, rows, now_ms)


def dispatch_row(slug, index, action, now_ms):
    task = action.task
    return {
        "event_id": f"dispatch:{slug}:{action.rule}:{now_ms}:{index}",
        "ledger": slug,
        "ts_ms": now_ms,
        "plan": task.get("plan_url", ""),
        "phase": task.get("phase", ""),
        "slice": task.get("plan_slice", ""),
        "task": task.get("id", ""),
        "rule": action.rule,
        "mode": action.mode,
        "action": action.text,
    }


def _open(task):
    return task.get("state") != "done" and not task.get("out_of_scope")


def _fixed(doc):
    urgent = {t["id"] for t in doc["tasks"] if t.get("rank") == "urgent"}
    return _ranked_by(doc, ledger_rank.OPERATOR) | (_ranked_by(doc, AUTHOR) & urgent)


def _banded(doc: dict[str, Any], back: set[str] | None = None) -> set[str]:
    urgent = {t["id"] for t in doc["tasks"] if t.get("rank") == "urgent"}
    return _fixed(doc) | _deferred(doc, back) | urgent


def _deferred(doc: dict[str, Any], back: set[str] | None = None) -> set[str]:
    low = {t["id"] for t in doc["tasks"] if t.get("rank") == ledger_rank.RANKS[-1]}
    unranked = {t["id"] for t in doc["tasks"] if t.get("rank") not in ledger_rank.RANKS and ledger_rank.generated(t)}
    back = claim_order.deferred(doc) if back is None else back
    return (_ranked_by(doc, SWARM) & low) | unranked | back


def _ranked_by(doc, author):
    stamps = doc.get("_meta", {}).get("stamps", {})
    return {
        t["id"] for t in doc["tasks"] if "rank" in t and stamps.get(f"tasks/{t['id']}/rank", {}).get("by") == author
    }


def _lineage(node, nodes):
    seen = []
    while node in nodes and node not in seen:
        seen.append(node)
        node = nodes[node][1]
    return seen


def _downstream(task_id, waiters):
    found, stack = set(), [task_id]
    while stack:
        for waiter in waiters[stack.pop()]:
            if waiter not in found and waiter != task_id:
                found.add(waiter)
                stack.append(waiter)
    return found


HOLDING_STATES = ("claimed", "pr")


def _focus_order(doc: dict[str, Any], caps: dict[str, int] | None = None, weight: int = 50) -> dict[str, int]:
    """Focused tasks sort first, except in a lane already at its focus-weight share of claimed/pr tasks."""
    targets = [row.get("target") for row in doc.get("freezes", []) if row.get("verb") == "focus"]
    nodes, _ = hierarchy.project(doc)
    tasks = doc["tasks"]

    def match(t):
        covers = {*_lineage(f"tasks/{t['id']}", nodes), f"lane:{t.get('lane')}", f"kind:{t.get('kind', 'code')}"}
        return next((index for index, target in enumerate(targets) if target in covers), None)

    matched = {t["id"]: match(t) for t in tasks}
    holding = Counter(t.get("lane") for t in tasks if t.get("state") in HOLDING_STATES and matched[t["id"]] is not None)
    cap = {
        lane: max(1, (count * weight) // 100) if count > 0 and weight > 0 else 0 for lane, count in (caps or {}).items()
    }
    order = {}
    for t in tasks:
        index, lane = matched[t["id"]], t.get("lane")
        over_cap = lane in cap and holding.get(lane, 0) >= cap[lane]
        order[t["id"]] = len(targets) if index is None or over_cap else index
    return order


def _work(count):
    return f"{count} open task" if count == 1 else f"{count} open tasks"
