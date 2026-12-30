"""Operator priority preemption asks a holder to push and hand off when urgent or focused work remains claimable
one tick after its lane fills, or urgent work one tick after every hive that admits it runs out of room.
Deferred follow ups precede planned work; nondeferred urgent holders are protected.
Eligible unfocused holders are preferred. Urgent waiting work falls back to focused nonurgent holders.
A holder with pushed work is spared for a bounded time, except from a waiting task marked critical, the outage mark.
Nothing is frozen; the freed seat is held for the waiting task: its lane is reserved
until the task is claimed or the ask's ten minute window expires, so the autoscaler and the plan floor read the
reservation back and give that seat to no other lane."""

import json
import os
from collections.abc import Callable
from dataclasses import dataclass
from functools import cache, partial
from typing import Any

from scripts.inbox import store as inbox_store
from scripts.swarm import dispatcher, freeze, hash_pages, plan_cap_floor, swarm_lanes
from scripts.swarm.probe import ROOT
from scripts.swarm.store import AgentRecord, RedisStore
from scripts.swarm_ledger import ledger_rank
from scripts.swarm_ledger.repository import hierarchy

SENDER = "swarm"
REF = "preempt"
WAITING = "preempt-waiting"
ASKED = "preempt-asked"
VICTIMS = "preempt-victims"
EPISODE = "preempt-episode"
LANE = "preempt-lane"
RECENT = "preempt-recent-victim"
ANSWER_MS = 10 * 60_000
VICTIM_MS = 30 * 60_000
PUSHED_MINUTES = "AGENTIHOOKS_PREEMPT_PUSHED_MINUTES"
DEFAULT_PUSHED_MINUTES = 45
URGENT = "urgent"
YIELDED = 0.5
HANDOFF = (
    "Push your branch now, write a Handoff v2 with the handoff skill "
    "naming where you stopped, run agentihooks swarm {slug} handoff <doc> --reason operator, and stop. Your task "
    "reopens for a later seat and nothing is frozen. Close this message with agentihooks msg close and its id, done."
)
_TEXT = (
    "Operator priority on swarm {slug}: task {waiting} is urgent or focused and waits for a seat while [held], and "
    "your task {task} ranks lower. " + HANDOFF
)
TEXT = _TEXT.replace("[held]", "every {lane} seat is busy")
ROOM_TEXT = _TEXT.replace("[held]", "no hive that takes {lane} work has room for one more agent")


def _places(lane: str, task: dict) -> str:
    return ""


def _anywhere(lane: str, task: dict[str, Any], holder: AgentRecord) -> bool:
    return True


def _unpushed(task: dict[str, Any], holder: AgentRecord) -> int | None:
    return None


def _unknown(holder: AgentRecord) -> bool | None:
    return None


def _roomy(lane: str, task: dict[str, Any]) -> frozenset[str]:
    return frozenset()


@dataclass(frozen=True)
class Placement:
    """probe(lane, task) says why placement refuses the task now, empty when it would place; eligible(lane, task,
    holder) says whether the holder's hive could place the task once the holder leaves; pushed(task, holder) says when
    the first commit the holder pushed for its own task was written, None when it pushed none; crowded(lane, task) names
    the live hives that admit the task when each of them is out of room, empty while one may have room."""

    probe: Callable[[str, dict[str, Any]], str] = _places
    eligible: Callable[[str, dict[str, Any], AgentRecord], bool] = _anywhere
    pushed: Callable[[dict[str, Any], AgentRecord], int | None] = _unpushed
    crowded: Callable[[str, dict[str, Any]], frozenset[str]] = _roomy
    safe: Callable[[AgentRecord], bool | None] = _unknown


@dataclass(frozen=True)
class Seats:
    rows: dict
    ended: Callable
    owner: Callable
    ready: Callable
    placement: Placement
    view: Callable[..., Any] | None = None

    def holds(self, agent) -> bool:
        return not self.ended(agent, self.rows) and self.owner(agent, self.rows.get(agent.task, {}))

    def claim_view(self, slug: str, store: Any, doc: dict[str, Any], dispatched: Callable[..., Any] | None) -> Any:
        """One claim view for the pass, or None when the seats carry no builder."""
        view: Callable[..., Any] | None = self.view
        return view(slug, store, self.rows, doc, dispatched) if view else None

    def claimable(
        self,
        slug: str,
        store: Any,
        doc: dict[str, Any],
        lane: str,
        dispatched: Callable[..., Any] | None,
        claims: Any,
    ) -> list[dict[str, Any]]:
        """The lane's ready tasks, read from the pass's claim view when there is one."""
        extra: dict[str, Any] = {"claims": claims} if claims is not None else {}
        ready: Callable[..., list[dict[str, Any]]] = self.ready
        return ready(slug, store, self.rows, doc, lane, dispatched, **extra)


def probe(runtime, lane: str, task: dict) -> str:
    from scripts.swarm.profile_choice import ProfileUnresolved
    from scripts.swarm.seat_spawn import placed_elsewhere

    try:
        return placed_elsewhere(runtime, lane, task)
    except ProfileUnresolved as exc:
        return f"profile unresolved: {exc}"


@dataclass(frozen=True)
class LaneSnapshot:
    """crowded holds each urgent task of a lane below its cap that no hive has room for, with its lane and the holders
    on the hives that admit it."""

    full: dict[str, tuple[list[dict[str, Any]], list[AgentRecord]]]
    occupancy: tuple[tuple[str, int, int], ...]
    crowded: tuple[tuple[str, dict[str, Any], list[AgentRecord]], ...] = ()


@dataclass(frozen=True)
class Decision:
    occupancy: tuple[tuple[str, int, int], ...]
    holder_focused: bool
    holder_rank: str | None
    waiting_rank: str | None


def _capture(
    snapshot: LaneSnapshot, holder: dict[str, Any], waiting: dict[str, Any], doc: dict[str, Any], graph: dict[str, Any]
) -> Decision:
    chain = freeze.ancestry(holder, graph)
    focused = any(r["verb"] == "focus" and freeze.covers(r["target"], holder, chain) for r in doc.get("freezes") or [])
    return Decision(snapshot.occupancy, focused, holder.get("rank"), waiting.get("rank"))


def _decision(decision: Decision) -> str:
    return json.dumps(
        {
            "lanes": {lane: {"held": held, "cap": cap} for lane, held, cap in decision.occupancy},
            "holder_focused": decision.holder_focused,
            "holder_rank": decision.holder_rank,
            "waiting_rank": decision.waiting_rank,
        },
        sort_keys=True,
        separators=(",", ":"),
    )


def run(slug: str, config: Any, store: Any, doc: dict, now_ms: int, seats: Seats) -> list[str]:
    """One pass. The order of the tasks and the claim view cost seconds of processor on a large ledger, so they are made
    once and only for a pass with a full lane or an urgent task that no hive has room for."""
    from scripts.swarm import capacity

    caps = capacity.caps(capacity.read(store, slug), config, plan_cap_floor.open_plans(doc["tasks"]))
    agents = store.agents(slug)
    holders = {lane: [a for a in agents if a.lane == lane and seats.holds(a)] for lane in caps}
    occupancy = tuple((lane, len(holders[lane]), cap) for lane, cap in caps.items())
    seated = [a for held in holders.values() for a in held]
    if 0 < config.max_agents < len(seated):
        return step(slug, store, seats.rows, doc, LaneSnapshot({}, occupancy), now_ms, seats.placement)

    @cache
    def order() -> tuple[Any, Any]:
        dispatched = yielding(store, slug, doc, dispatcher.claim_key(config, doc, swarm_lanes.held_tasks(agents)))
        return dispatched, seats.claim_view(slug, store, doc, dispatched)

    def claimable(lane: str) -> list[dict[str, Any]]:
        return seats.claimable(slug, store, doc, lane, *order())

    full = {lane: (claimable(lane), holders[lane]) for lane, held, cap in occupancy if cap and held >= cap}
    crowded: list[tuple[str, dict[str, Any], list[AgentRecord]]] = []
    for lane in (lane for lane, held, cap in occupancy if held < cap):
        hives = {task["id"]: seats.placement.crowded(lane, task) for task in doc["tasks"] if _urgent_open(task, lane)}
        if any(hives.values()):
            crowded += [
                (lane, task, [a for a in seated if (a.hive or ROOT) in hives[task["id"]]])
                for task in claimable(lane)
                if hives.get(task["id"])
            ]
    snapshot = LaneSnapshot(full, occupancy, tuple(crowded))
    return step(slug, store, seats.rows, doc, snapshot, now_ms, seats.placement)


def _urgent_open(task: dict[str, Any], lane: str) -> bool:
    return task.get("lane") == lane and task.get("rank") == URGENT and task.get("state") == "open"


def yielding(
    store: RedisStore,
    slug: str,
    doc: dict[str, Any],
    dispatched: Callable[[dict[str, Any]], tuple[float, int]] | None,
) -> Any:
    """A guarded handoff successor of other work sorts just behind urgent work while an urgent task is open."""
    if dispatched is None or not any(t.get("rank") == URGENT and t.get("state") == "open" for t in doc["tasks"]):
        return dispatched

    handoffs = store.handoff_tasks(slug, [task["id"] for task in doc["tasks"] if task.get("state") == "open"])

    def key(task: dict[str, Any]) -> tuple[float, int]:
        band, position = dispatched(task)
        if task.get("rank") != URGENT and task["id"] in handoffs:
            return max(band, YIELDED), position
        return band, position

    return key


def preferred(task: dict, doc: dict, graph: dict, back: set[str] | None = None) -> bool:
    from scripts.swarm import claim_order

    back = claim_order.deferred(doc) if back is None else back
    if task.get("id") in back:
        return False
    if not task.get("id") or task.get("rank") == URGENT:
        return True
    chain = freeze.ancestry(task, graph)
    return any(r["verb"] == "focus" and freeze.covers(r["target"], task, chain) for r in doc.get("freezes") or [])


def step(
    slug: str,
    store: RedisStore,
    rows: dict,
    doc: dict,
    full: dict | LaneSnapshot,
    now_ms: int,
    placement: Placement = Placement(),
) -> list[str]:
    """full maps each lane whose every seat is busy to its claimable tasks in claim order and its live holders;
    placement probes each waiting task and the holders whose hives could take it."""
    from scripts.hive import placement_waits
    from scripts.swarm import claim_order

    snapshot = full if isinstance(full, LaneSnapshot) else LaneSnapshot(full, ())
    back = claim_order.deferred(doc)
    graph, redis = hierarchy.project(doc)[0], store.redis
    waits = [(lane, task, holders, False) for lane, (ready, holders) in snapshot.full.items() for task in ready]
    waits += [(lane, task, holders, True) for lane, task, holders in snapshot.crowded]
    holding = {a.name for _, holders in snapshot.full.values() for a in holders}
    holding |= {a.name for _, _, holders in snapshot.crowded for a in holders}
    seen, asked = redis.smembers(store.key(slug, WAITING)), hash_pages.picked(redis, store.key(slug, ASKED), holding)
    refused = placement_waits.read(store, slug)
    waiting, actions = set(), []
    for lane, task, holders, crowded in waits:
        if not preferred(task, doc, graph, back):
            continue
        waiting.add(task["id"])
        if task["id"] not in seen or _pending(redis, store.key(slug, EPISODE, task["id"]), now_ms):
            continue
        if not crowded and _refused(refused.get(task["id"]), lane, now_ms):
            continue
        victim = _victim(
            [a for a in holders if a.name not in asked and not _recent_victim(slug, store, a.task, now_ms)],
            rows,
            doc,
            graph,
            back,
            partial(_askable, placement, lane, task, rows, now_ms),
            task.get("rank") == URGENT,
        )
        if victim is not None and not placement.probe(lane, task):
            decision = _capture(snapshot, rows[victim.task], task, doc, graph)
            text = ROOM_TEXT if crowded else TEXT
            asked[victim.name] = json.dumps([task["id"], now_ms])
            redis.hset(store.key(slug, ASKED), victim.name, asked[victim.name])
            redis.hset(store.key(slug, VICTIMS), victim.name, task["id"])
            redis.set(store.key(slug, EPISODE, task["id"]), now_ms, px=ANSWER_MS)
            redis.set(store.key(slug, LANE, task["id"]), lane, px=ANSWER_MS)
            redis.set(store.key(slug, RECENT, victim.task), now_ms, px=VICTIM_MS)
            actions += [
                f"{action} decision={_decision(decision)}"
                for action in _ask(inbox_store.InboxStore(redis), slug, lane, victim, task["id"], now_ms, text)
            ]
    for task_id in seen - waiting:
        still_open = rows.get(task_id, {}).get("state") == "open"
        if still_open and _pending(redis, store.key(slug, EPISODE, task_id), now_ms):
            waiting.add(task_id)
    redis.delete(store.key(slug, WAITING))
    if waiting:
        redis.sadd(store.key(slug, WAITING), *waiting)
    _replace(redis, store.key(slug, ASKED), asked)
    return actions


def _pending(redis: Any, key: str, now_ms: int) -> bool:
    at = redis.get(key)
    return at is not None and now_ms - int(at) < ANSWER_MS


def reserved_lanes(store: RedisStore, slug: str, now_ms: int) -> frozenset[str]:
    """Each lane holding a seat for a waiting urgent or focused task until it is claimed or its episode expires."""
    return frozenset(lane for lane, _ in reservations(store, slug, now_ms).values())


def reservations(store: RedisStore, slug: str, now_ms: int) -> dict[str, tuple[str, int]]:
    """The lane that holds a seat for each waiting urgent or focused task an agent was asked to hand off for, and when
    that agent was asked or the task last claimed."""
    waiting = list(store.redis.smembers(store.key(slug, WAITING)))
    if not waiting:
        return {}
    found = store.redis.mget([store.key(slug, field, task_id) for field in (EPISODE, LANE) for task_id in waiting])
    asked, lanes = found[: len(waiting)], found[len(waiting) :]
    return {
        task_id: (lane, int(at))
        for task_id, at, lane in zip(waiting, asked, lanes, strict=True)
        if lane and at is not None and now_ms - int(at) < ANSWER_MS
    }


def gave_way(store: RedisStore, slug: str, tasks: list[str], now_ms: int) -> frozenset[str]:
    """The tasks whose agent was asked to hand off for an urgent or focused one, in the last VICTIM_MS."""
    if not tasks:
        return frozenset()
    found = store.redis.mget([store.key(slug, RECENT, task_id) for task_id in tasks])
    return frozenset(
        task_id for task_id, at in zip(tasks, found, strict=True) if at is not None and now_ms - int(at) < VICTIM_MS
    )


def attempted(store: RedisStore, slug: str, task_id: str, now_ms: int) -> None:
    redis = store.redis
    redis.set(store.key(slug, EPISODE, task_id), now_ms, px=ANSWER_MS, xx=True)
    redis.pexpire(store.key(slug, LANE, task_id), ANSWER_MS)


def _refused(wait, lane, now_ms):
    from scripts.hive import placement_waits

    return wait is not None and wait["lane"] == lane and now_ms - wait["seen_at"] < placement_waits.WAIT_MS


def take_victim(store, slug: str, name: str) -> bool:
    return bool(store.redis.hdel(store.key(slug, VICTIMS), name))


def _recent_victim(slug: str, store: RedisStore, task: str, now_ms: int) -> bool:
    at = store.redis.get(store.key(slug, RECENT, task))
    return at is not None and now_ms - int(at) < VICTIM_MS


def _askable(
    placement: Placement, lane: str, waiting: dict[str, Any], rows: dict[str, Any], now_ms: int, holder: AgentRecord
) -> bool:
    if not placement.eligible(lane, waiting, holder) or placement.safe(holder) is not True:
        return False
    raw = os.environ.get(PUSHED_MINUTES)
    limit = (int(raw) if raw and raw.isdecimal() else DEFAULT_PUSHED_MINUTES) * 60_000
    if not limit or waiting.get("critical"):
        return True
    pushed_at = placement.pushed(rows[holder.task], holder)
    return pushed_at is None or now_ms - pushed_at >= limit


def _victim(
    holders: list[AgentRecord],
    rows: dict[str, Any],
    doc: dict[str, Any],
    graph: dict[str, Any],
    back: set[str],
    askable: Callable[[AgentRecord], bool],
    urgent: bool,
) -> AgentRecord | None:
    candidates = [
        a for a in holders if rows.get(a.task, {}).get("id") and (a.task in back or rows[a.task].get("rank") != URGENT)
    ]
    lower = [a for a in candidates if not preferred(rows[a.task], doc, graph, back)]

    def lowest(pool: list[AgentRecord]) -> AgentRecord | None:
        ranked = sorted(
            pool, key=lambda a: (a.task in back, ledger_rank.order(rows[a.task]), a.started_at), reverse=True
        )
        return next((a for a in ranked if askable(a)), None)

    victim = lowest(lower)
    return lowest(candidates) if victim is None and urgent else victim


def _ask(
    inbox: inbox_store.InboxStore, slug: str, lane: str, victim: AgentRecord, waiting: str, now_ms: int, text: str
) -> list[str]:
    text = text.format(slug=slug, waiting=waiting, lane=lane, task=victim.task)
    item = inbox.send(SENDER, victim.name, text, ref=f"{REF}:{waiting}:{now_ms}", task=victim.task)
    return [f"asked {victim.name} to hand off task {victim.task} for urgent task {waiting} as message {item.id}"]


def _replace(redis, key, mapping):
    redis.delete(key)
    if mapping:
        redis.hset(key, mapping=mapping)
