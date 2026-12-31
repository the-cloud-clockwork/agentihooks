"""Which tasks a lane may claim, offered to the lane's work queue on every hub pass.

An offer's id carries the task's claim generation, so the bus drops a repeat only inside its dedupe window.
"""

import sys
import threading
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from functools import cached_property
from typing import Any

from scripts.events import subjects
from scripts.events.bus import Bus, Delivery, WorkQueue
from scripts.events.config import BusConfig, QueuePolicy
from scripts.events.envelope import Envelope
from scripts.events.scope import LANES
from scripts.swarm import (
    claim_hold,
    claim_order,
    freeze,
    lane_settings,
    offer_quota,
    swarm_lanes,
)
from scripts.swarm.ledger_client import LedgerClient
from scripts.swarm.probe import ROOT
from scripts.swarm.store import EVENTS_ENGINE, SLAVE, RedisStore, SwarmConfig, SwarmError, connect
from scripts.swarm_ledger.repository import hierarchy

AUTHOR = "readiness"
UNFIT_NAK_MS = 5_000
ORDERED = claim_order.ORDERED
REST = claim_order.REST
FOLLOWUP = claim_order.FOLLOWUP


Classes = claim_order.Priority


@dataclass(frozen=True)
class Snapshot:
    slug: str
    rows: dict[str, Any]
    doc: dict[str, Any]
    graph: dict
    fix: str
    claimed: Callable[[str], bool]
    admits: Callable[[dict], bool]
    weights: Sequence[int] = lane_settings.DEFAULT_WEIGHTS
    held: tuple[str, ...] = ()

    @cached_property
    def classes(self) -> Classes:
        """The classes of the snapshot's offers, worked out once for every read of the snapshot."""
        return _classes(self.doc)

    @cached_property
    def admitted(self) -> frozenset[str] | None:
        """The focus queue of the snapshot's document, worked out once for every claimable check over it."""
        return admitted_queue(self.doc, self.graph, self.rows, self.classes)

    @cached_property
    def split(self) -> swarm_lanes.Split:
        """The shares of the swarm lanes, ``held`` naming the task of each live worker agent."""
        back = {task_id for task_id, task in self.rows.items() if self.classes.band(task)[0] == FOLLOWUP}
        return swarm_lanes.split(self.doc, self.held, self.weights, self.fix, back)

    @cached_property
    def line(self) -> list[dict[str, Any]]:
        """The claimable tasks in the order the hub offers them, worked out once for the offers and their places."""
        return _line(self)

    @cached_property
    def places(self) -> dict[str, int]:
        return {task["id"]: place for place, task in enumerate(self.line)}


def _classes(doc: dict[str, Any]) -> Classes:
    """Class tasks with the shared claim priority decision."""
    return claim_order.priority(doc)


def admitted_queue(doc: dict[str, Any], graph: dict, rows: dict[str, Any], classes: Classes) -> frozenset[str] | None:
    """The admitted focus queue ``ready`` and ``claim_hold.holds`` take, or None when every queued task is a follow up
    with no further precedence over the rest, the one case where passing the queue would hold nothing extra."""
    admitted = freeze.admitted(doc, graph)
    if admitted and all(task_id in rows and classes.band(rows[task_id])[0] == FOLLOWUP for task_id in admitted):
        return None
    return admitted


def _on_events(store: RedisStore, slug: str) -> bool:
    try:
        return store.config(slug).engine == EVENTS_ENGINE
    except SwarmError:
        return False
    except (KeyError, ValueError, TypeError, AttributeError) as exc:
        print(
            f"readiness: swarm={slug} left out, its config is malformed: {type(exc).__name__}: {exc}", file=sys.stderr
        )
        return False


class Source:
    def __init__(self, store: RedisStore | None = None, ledger: LedgerClient | None = None) -> None:
        self._store = store
        self._ledger = ledger or LedgerClient(service=True)
        self._exported: dict[str, tuple[int, dict[str, Any]]] = {}
        self._fetching: dict[str, threading.Lock] = {}
        self._guard = threading.Lock()

    def slugs(self) -> list[str]:
        self._store = self._store or connect()
        found = [slug for slug in self._store.slugs() if _on_events(self._store, slug)]
        with self._guard:
            self._exported = {slug: kept for slug, kept in self._exported.items() if slug in found}
        return found

    def state(self, slug: str) -> dict[str, Any]:
        """The export of ``slug`` at the revision read while holding the swarm's lock, fetched again only when that
        revision is newer than the kept one, with task rows of the caller's own so a field a reader sets on a row never
        reaches the kept copy; values nested inside a row and the other export keys stay shared and are read only."""
        with self._guard:
            fetching = self._fetching.setdefault(slug, threading.Lock())
        with fetching:
            rev = self._ledger.metadata(slug)["_meta"]["rev"]
            kept = self._exported.get(slug)
            if kept is None or kept[0] < rev:
                kept = (rev, self._ledger.state(slug))
                with self._guard:
                    self._exported[slug] = kept
        return {**kept[1], "tasks": [dict(row) for row in kept[1]["tasks"]]}

    def snapshot(self, slug: str) -> Snapshot:
        self._store = self._store or connect()
        config = self._store.config(slug)
        doc = self.state(slug)
        rows = {task["id"]: task for task in doc["tasks"]}
        agents = self._store.agents(slug)
        owned = {agent.task for agent in agents if agent.state != "finished"}
        fix = freeze.fix_phase(config)
        view = Snapshot(
            slug,
            rows,
            doc,
            hierarchy.project(doc)[0],
            fix,
            lambda task_id: task_id in owned or self._store.claimant(slug, task_id) is not None,
            lambda task: config.state == "running",
            config.lane_weights,
            swarm_lanes.held_tasks(agents),
        )
        from scripts.swarm import lease, swarm_priority

        swarm_priority.refresh(self._store, view, lease.now_ms(self._store))
        return view


def ready(
    task: dict, rows: dict, doc: dict, graph: dict, fix: str, admitted_queue: Any = freeze.UNCACHED, slug: str = ""
) -> bool:
    return (
        task.get("state") == "open"
        and task.get("lane") != SLAVE
        and not task.get("out_of_scope")
        and not task.get("merged_into")
        and not claim_hold.holds(task, rows, doc, graph, fix, admitted_queue, slug)  # pyright: ignore[reportUnknownArgumentType]
    )


def claimable(task: dict, lane: str, view: Snapshot) -> bool:
    return (
        task.get("lane") == lane
        and ready(task, view.rows, view.doc, view.graph, view.fix, admitted_queue=view.admitted, slug=view.slug)
        and not view.claimed(task["id"])
        and view.admits(task)
    )


def generation(task: dict) -> int:
    return task.get("claim_generation") or 0


def offer_id(slug: str, task: Mapping[str, Any]) -> str:
    """A workstation task's offer carries the root hive in its id, so the offer pinned there is never deduplicated
    against the unpinned one withdrawn when the task turned workstation."""
    pin = f":{ROOT}" if task.get("workstation") else ""
    return f"ready:{slug}:{task['id']}:{generation(task)}{pin}"


def queue_name(slug: str, lane: str) -> str:
    return subjects.subject(slug, "ready", lane)


def offer(task: dict[str, Any], view: Snapshot, now_ms: int) -> Envelope:
    data: dict[str, Any] = {
        "lane": task["lane"],
        "generation": generation(task),
        "quota": offer_quota.restrictions(task),
    }
    if hive := task.get("hive") or (ROOT if task.get("workstation") else None):
        data["hive"] = hive
    if needs := task.get("needs"):
        data["needs"] = list(needs)
    return Envelope(
        id=offer_id(view.slug, task),
        type="task.ready",
        swarm=view.slug,
        entity="task",
        key=task["id"],
        version=generation(task),
        time=now_ms,
        author=AUTHOR,
        data=data,
    )


def placeable(task: Mapping[str, Any], hive: str, capabilities: Callable[[], Iterable[str]]) -> bool:
    """Only the root hive takes a workstation task, and no hive takes a task pinned to another hive or one needing what
    it lacks; its capabilities are read only for a task that names needs."""
    needs: set[str] = set(task.get("needs") or ())
    return (
        (hive == ROOT or not task.get("workstation"))
        and task.get("hive") in (None, "", hive)
        and (not needs or needs <= set(capabilities()))
    )


def unplaceable(task: Mapping[str, Any], hive: str, record: Mapping[str, Any], pod: str = "") -> str:
    """Why the hive of the record, or its named pod, never takes the task: it drains, its record excludes the task's
    lane or the role that lane runs, or the task is not placeable there; empty when the hive may take the task."""
    from scripts.hive import placement
    from scripts.hive.launch import ROLE_PROFILES

    if placement.YES in (record.get("draining"), record.get("members", {}).get(pod, {}).get("draining")):
        return "the hive is draining"
    lane = task.get("lane")
    excluded: set[str] = set(record.get("excluded") or [])
    roles = [role for role, runs in ROLE_PROFILES.items() if runs == lane]
    if named := [name for name in (lane, *roles) if name in excluded]:
        return f"the hive excludes {named[0]}"
    if not placeable(task, hive, lambda: record.get("capabilities", [])):
        return "the task is workstation off the root hive, pinned to another hive or needs what the hive lacks"
    return ""


def root_only(task: Mapping[str, Any]) -> bool:
    """A task only the root hive takes: one pinned to it, or a workstation task pinned to no other hive."""
    return task.get("hive") == ROOT or (bool(task.get("workstation")) and not task.get("hive"))


def root_waiting(view: Snapshot, capabilities: Callable[[], Iterable[str]]) -> list[str]:
    """The ids of the snapshot swarm's claimable tasks only the root hive takes and can place, each keeping one root
    slot from work any hive can run; root's capabilities are read only for a task that names needs."""
    rows: Any = view.rows
    return [
        task["id"]
        for task in rows.values()
        if root_only(task)
        and task.get("lane")
        and placeable(task, ROOT, capabilities)
        and claimable(task, task["lane"], view)
    ]


def fits(event: Envelope, hive: str, capabilities: Callable[[], Iterable[str]]) -> bool:
    data: Any = event.data
    return placeable(data, hive, capabilities)


def declared(store: Any, hive: str) -> Callable[[], list[str]]:
    """The capabilities a hive registered in the store's Redis, read when called."""

    def capabilities() -> list[str]:
        from scripts.hive import registry

        record: Any = registry.show(store.redis, hive) or {}
        return list(record.get("capabilities", []))

    return capabilities


def anywhere(event: Envelope) -> bool:
    return True


def offers(view: Snapshot, now_ms: int) -> list[Envelope]:
    """Each claimable task's offer, in the order of the snapshot's line."""
    return [offer(task, view, now_ms) for task in view.line]


def offerable(task: dict[str, Any], view: Snapshot) -> bool:
    """Whether the hub offers the task to the agents of its role lane now."""
    return (
        task.get("lane") in LANES
        and (not task.get("workstation") or task.get("hive") in (None, "", ROOT))
        and claimable(task, task["lane"], view)
    )


def view_of(config: SwarmConfig, doc: dict[str, Any], held: Iterable[str]) -> Snapshot:
    """The claim view of a ledger while agents hold the tasks ``held``, for the shares of the swarm lanes; it reads a
    paused swarm as a running one, since a pause holds every lane alike."""
    owned = tuple(held)
    rows = {task["id"]: task for task in doc["tasks"]}
    graph, fix = hierarchy.project(doc)[0], freeze.fix_phase(config)
    return Snapshot(config.slug, rows, doc, graph, fix, owned.__contains__, lambda _: True, config.lane_weights, owned)


def _line(view: Snapshot) -> list[dict[str, Any]]:
    """The claimable tasks in one swarm lane: focused and urgent tasks first, then the tasks under an operator order,
    oldest order first, then the rest, then the follow ups no operator order, rank pin or backed focus lifts, each by
    ledger rank band and focused tasks by focus record order. Over several swarm lanes each keeps that order, urgent
    tasks go first, and each next task comes from the lane furthest under its share of the live worker agents."""
    from scripts.swarm import focus_budget

    ready = [(task["lane"], task) for task in view.rows.values() if offerable(task, view)]
    focus, unfocused, band = view.classes
    return view.split.deal(task for _, task in focus_budget.ordered(ready, focus, band, unfocused))


def publish(
    bus: Bus,
    view: Snapshot,
    now_ms: int,
    policy: QueuePolicy = QueuePolicy(),
    clock: Callable[[], int] | None = None,
) -> list[str]:
    """Opens every lane queue first, so a hive polling a lane with no offer yet finds its stream provisioned, and
    withdraws the stale offers there before the fresh ones join them; an offer still queued is not offered again, so
    one that waits past the dedupe window stays a single copy, unless it waits ``behind`` an offer the hub would offer
    before it, when it is taken off the line and offered again after it. An offer carries the time ``clock`` reads as
    it is placed, since its age counts from there and a slow pass places it long after ``now_ms``."""
    events = offers(view, now_ms)
    lanes = dict.fromkeys([*LANES, *(event.data["lane"] for event in events)])
    queues = {lane: bus.queue(queue_name(view.slug, lane), policy) for lane in lanes}
    placed: set[str] = set()
    for lane, queue in queues.items():
        placed |= _line_up(queue, [event for event in events if event.data["lane"] == lane], view, now_ms, clock)
    return [event.id for event in events if event.id in placed]


def _line_up(
    queue: WorkQueue, rest: list[Envelope], view: Snapshot, now_ms: int, clock: Callable[[], int] | None
) -> set[str]:
    """Places one lane's offers, given in the order the hub offers them, and returns the ids placed. The fresh offers
    ahead of the first one to move go out before anything moves, so one the bus refuses moves nothing. A young offer a
    hive holds stays, so no second hive gets it."""
    kept = _sweep(queue, view)
    waiting = {event.id for event in kept}
    placed: list[Envelope] = []

    def place(event: Envelope, copy: str = "") -> bool:
        stamped = replace(event, time=clock()) if clock else event
        if taken := queue.offer(stamped, copy):
            placed.append(stamped)
        return taken

    moving = behind(kept, placed, view, now_ms)
    while rest and rest[0].id not in moving:
        event, *rest = rest
        if event.id not in waiting and place(event):
            moving = behind(kept, placed, view, now_ms)
    if rest:
        fresh = [event for event in rest if event.id not in waiting]
        moving = behind(kept, [*placed, *fresh], view, now_ms) & {event.id for event in rest}
        copies = queue.recall(lambda event, held: event.id in moving and not (held and _young(event, now_ms)))
        for event in rest:
            if event.id in copies or event.id not in waiting:
                place(event, copies.get(event.id, ""))
    return {event.id for event in placed}


def _sweep(queue: WorkQueue, view: Snapshot) -> list[Envelope]:
    """The queue's waiting offers in stream order once its stale offers are withdrawn."""
    kept: list[Envelope] = []

    def swept(event: Envelope) -> bool:
        if stale(event, view) or event.data.get("quota") != offer_quota.restrictions(view.rows[event.key]):
            return True
        kept.append(event)
        return False

    queue.withdraw(swept)
    return kept[::-1]


def behind(kept: list[Envelope], fresh: list[Envelope], view: Snapshot, now_ms: int) -> set[str]:
    """The ids of one lane's waiting offers that sit ahead of an offer the hub would offer before them, waiting or
    about to be offered. A better offer placed before the one ahead of it was handed back by a hive that cannot take
    it, which puts it last again every few seconds, so only an offer at least one dedupe window old moves behind it.
    An offer is graded by its place in the snapshot's line, so a focused offer raised to urgent passes the focused
    offers of a lower rank queued before it, and an offer passes those of a swarm lane further over its share. Offers
    of one swarm lane and one class, apart only by focus record or ledger order, never move behind each other."""
    classes, lanes, last = view.classes, view.split.lanes, len(view.places)

    def grade(event: Envelope) -> tuple[int, tuple[int | None, bool, tuple[int, ...]]]:
        unfocused, found, _ = classes.key(view.rows[event.key])
        return view.places.get(event.key, last), (lanes.get(event.key), unfocused, found)

    after = [(*grade(event), event.time) for event in fresh]
    moving: set[str] = set()
    for event in reversed(kept):
        (own, group), old = grade(event), not _young(event, now_ms)
        if any(own > better and group != other and (old or event.time <= placed) for better, other, placed in after):
            moving.add(event.id)
        after.append((own, group, event.time))
    return moving


def _young(event: Envelope, now_ms: int) -> bool:
    return now_ms - event.time < BusConfig().dedupe_window_ms


def stale(event: Envelope, view: Snapshot) -> bool:
    """An offer ``withdrawal`` names against the snapshot, or one whose pin differs from its task's, as when the task
    turned workstation and only the root hive may take it."""
    return bool(withdrawal(event, view) or event.id != offer_id(view.slug, view.rows[event.key]))


def withdrawal(event: Envelope, view: Snapshot) -> str:
    task = view.rows.get(event.key)
    if task is None:
        return "the task is gone"
    if view.claimed(task["id"]):
        return "it is claimed"
    if task.get("state") != "open":
        return f"it is {task.get('state')}"
    if generation(task) != event.version:
        return f"it is at generation {generation(task)}"
    if task.get("lane") != event.data["lane"]:
        return f"it moved to lane {task.get('lane')}"
    if not ready(task, view.rows, view.doc, view.graph, view.fix, slug=view.slug):
        return claim_hold.hold(task, view.rows, view.doc, view.graph, view.fix, view.slug) or "it is not ready"
    return "" if view.admits(task) else "the swarm is not running"


def take(
    queue: WorkQueue,
    view: Snapshot | Callable[[], Snapshot | None],
    timeout_ms: int,
    fit: Callable[[Envelope], bool] = anywhere,
) -> Delivery | None:
    """A view that yields no snapshot leaves the recheck to the hub, which admits the offer; an offer this hive may
    not take goes back to the queue for another hive without spending one of its deliveries, and the take ends once
    an offer it handed back comes round again, so one pass over the lane's unfit offers returns the poll."""
    handed: set[str] = set()
    while (delivery := queue.take(timeout_ms)) is not None:
        if not fit(delivery.event):
            queue.release(delivery, UNFIT_NAK_MS)
            if delivery.event.id in handed:
                return None
            handed.add(delivery.event.id)
            continue
        current = view() if callable(view) else view
        if current is None or not withdrawal(delivery.event, current):
            return delivery
        delivery.term()
    return None
