import json
import sys
from collections.abc import Callable, Generator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from typing import Any, cast

from scripts import seat_priority
from scripts.hive import lane_places, lanes
from scripts.inbox.seats import seat_address
from scripts.swarm import hold_expiry, orders, preempt, readiness
from scripts.swarm.execution import TERMINAL_STATES
from scripts.swarm.store import MASTER, AgentRecord
from scripts.swarm_v2 import masters as master_seats

READY = "ready-handoffs"
FRESH_MS = 120_000
HOLD = "swarm_priority.hold"
REFUSAL = "place-keeper-refusal"
REFUSAL_MS = 3_600_000
SHOWN = ContextVar[dict[str, Any] | None]("placement-answer", default=None)


class PlacementAnswer(list[dict[str, Any]]):
    def __init__(self, ranked: list[dict[str, Any]], unplaceable: list[dict[str, str]]) -> None:
        super().__init__(ranked)
        self.unplaceable = unplaceable


def handoffs(
    store: Any,
    view: readiness.Snapshot,
    now_ms: int,
    read: dict[str, dict[str, Any] | None] | None = None,
    *,
    focused: frozenset[str] | None = None,
) -> list[dict[str, Any]]:
    candidates = [row for row in view.rows.values() if readiness.offerable(row, view)]
    if focused is None:
        classes = view.classes
        focused = frozenset(
            row["id"] for row in candidates if classes.focus.get(row["id"], classes.unfocused) != classes.unfocused
        )
    envelopes = store.handoff_envelopes(view.slug, [row["id"] for row in candidates]) if read is None else read
    agents = store.agents(view.slug)
    yielded = preempt.gave_way(store, view.slug, [row["id"] for row in candidates], now_ms)
    result: list[dict[str, Any]] = []
    for row in candidates:
        if row["id"] in yielded:
            continue
        if row["id"] in focused and (at := orders.marked(row)) is not None:
            if not lane_places.read(store, view.slug, row["lane"], agents, now_ms, row["id"]).refusal(row["id"]):
                result.append({"task": row["id"], "lane": row["lane"], "at": at, "focused": True})
            continue
        envelope = envelopes.get(row["id"])
        if not envelope or envelope.get("reason") == "exit":
            continue
        at = int(datetime.fromisoformat(envelope.get("time") or "1970-01-01T00:00:00+00:00").timestamp() * 1000)
        if now_ms - at >= lane_places.KEPT_MS:
            from scripts.handoff import transfers

            pending = transfers.latest_for_seat(store, view.slug, row["id"], store.handoff_seat(view.slug, row["id"]))
            if not pending or pending.get("successor") or pending.get("binding", {}).get("state") != "pending":
                continue
        if lane_places.read(store, view.slug, row["lane"], agents, now_ms, row["id"]).refusal(row["id"]):
            continue
        result.append({"task": row["id"], "lane": row["lane"], "at": at})
    ranked = sorted(result, key=lambda row: (not row.get("focused"), row["at"], row["task"]))
    ordered = [row for row in candidates if orders.marked(row) is not None]
    return _with_a_hive(store, view, ranked, now_ms, ordered)


def _with_a_hive(
    store: Any, view: readiness.Snapshot, ranked: list[dict[str, Any]], now_ms: int, ordered: list[dict[str, Any]]
) -> PlacementAnswer:
    from scripts.hive import registry

    hives = [hive for hive in registry.hives(store.redis) if registry.live(hive, now_ms)] if ranked or ordered else []
    if not hives:
        return PlacementAnswer(ranked, [])
    tasks = {row["task"]: view.rows[row["task"]] for row in ranked}
    tasks.update({task["id"]: task for task in ordered})
    reasons = {
        task_id: [readiness.unplaceable(task, hive["id"], hive, hive["excluded"]) for hive in hives]
        for task_id, task in tasks.items()
    }
    kept = [row for row in ranked if not all(reasons[row["task"]])]
    rejected: list[dict[str, str]] = []
    for task in ordered:
        if all(reasons[task["id"]]):
            why = "; ".join(f"{hive['id']}: {reason}" for hive, reason in zip(hives, reasons[task["id"]], strict=True))
            rejected.append(
                {
                    "task": task["id"],
                    "title": task.get("title") or task["id"],
                    "reason": f"No live machine may take this ordered task: {why}",
                }
            )
    return PlacementAnswer(kept, rejected)


def publish(store: Any, slug: str, waiting: list[dict[str, Any]], now_ms: int) -> None:
    rejected = waiting.unplaceable if isinstance(waiting, PlacementAnswer) else []
    store.redis.set(
        store.key(slug, READY), json.dumps({"at": now_ms, "tasks": waiting, "unplaceable": rejected}), px=FRESH_MS
    )


def placement_status(store: Any, slug: str, now_ms: int) -> dict[str, Any]:
    raw = store.redis.get(store.key(slug, READY))
    if not raw:
        return {"state": "absent", "tasks": []}
    try:
        answer = json.loads(raw)
        if now_ms - answer["at"] > FRESH_MS:
            return {"state": "old", "tasks": []}
        rows = answer["unplaceable"]
        if not isinstance(rows, list) or not all(
            isinstance(row, dict)
            and all(isinstance(cast(dict[str, Any], row).get(key), str) for key in ("task", "title", "reason"))
            for row in cast(list[Any], rows)
        ):
            return {"state": "unreadable", "tasks": []}
    except (ValueError, KeyError, TypeError):
        return {"state": "unreadable", "tasks": []}
    return {"state": "fresh", "tasks": rows}


@contextmanager
def showing(placed: dict[str, Any]) -> Generator[None]:
    token = SHOWN.set(placed)
    try:
        yield
    finally:
        SHOWN.reset(token)


def refresh(store: Any, view: readiness.Snapshot, now_ms: int) -> None:
    from scripts.swarm import expert_lineage, hash_pages
    from scripts.swarm.store import SwarmError

    if not store.config(view.slug).max_agents:
        return
    publish(store, view.slug, handoffs(store, view, now_ms), now_ms)
    for raw in hash_pages.fields(store.redis, seat_priority.key(f"swarm:{view.slug}")).values():
        request = seat_priority.Request(**json.loads(raw)["request"])
        if request.lane != "expert":
            continue
        try:
            lineage = expert_lineage.get(store, view.slug, request.member.split("/", 1)[-1])
        except SwarmError:
            continue
        if lineage.state != expert_lineage.RUNNING:
            started(store, view.slug, request)


def hold(
    store: Any,
    slug: str,
    request: seat_priority.Request,
    now_ms: int,
    task: str = "",
    launching: str = "",
    *,
    dry_run: bool = False,
) -> str:
    live, cap = lanes.swarm_room(store, slug, launching)
    if not cap or request.lane in ("master", "slave"):
        return ""
    decision = seat_priority.check(
        store.redis, request, seat_priority.Room(f"swarm:{slug}", cap, live), dry_run=dry_run
    )
    if not decision.allowed:
        return f"{live} of {cap} agents in the swarm" if live >= cap else decision.reason
    if request.rank < seat_priority.Request("worker", "eng").rank:
        return ""
    if not hold_expiry.live(store.redis, HOLD):
        return ""
    ranked = _ranking(store, slug, now_ms)
    if ranked is None:
        print(f"hub: handoff ranking not read swarm={slug}: kept ranking missing, old or unreadable", file=sys.stderr)
        return ""
    first = _first(store, slug, ranked, now_ms)
    return "" if first is None or first["task"] == task else f"place kept for {_label(first)}"


def _ranking(store: Any, slug: str, now_ms: int) -> list[dict[str, Any]] | None:
    """The kept ranking; None when it is missing, old or unreadable."""
    raw = store.redis.get(store.key(slug, READY))
    try:
        decoded: object = json.loads(raw) if raw else {}
        waiting = cast(dict[str, Any], decoded)
        usable = (
            isinstance(decoded, dict)
            and isinstance(waiting.get("tasks"), list)
            and now_ms - waiting["at"] <= FRESH_MS
            and all(
                isinstance(row, dict)
                and isinstance(cast(dict[str, Any], row).get("task"), str)
                and bool(cast(dict[str, Any], row)["task"])
                and isinstance(cast(dict[str, Any], row).get("lane"), str)
                and bool(cast(dict[str, Any], row)["lane"])
                for row in waiting["tasks"]
            )
        )
    except (ValueError, KeyError, TypeError):
        return None
    return waiting["tasks"] if usable else None


def _first(store: Any, slug: str, ranked: list[dict[str, Any]], now_ms: int) -> dict[str, Any] | None:
    """The first ranked task that still waits and whose lane has room for it."""
    agents = store.agents(slug)
    for candidate in ranked:
        wanted = candidate["task"]
        if not candidate.get("focused") and not store.redis.exists(store.key(slug, "handoff-envelope", wanted)):
            continue
        if store.claimant(slug, wanted) or any(
            row.task == wanted and row.state not in TERMINAL_STATES for row in agents
        ):
            continue
        if lane_places.read(store, slug, candidate["lane"], agents, now_ms, wanted).refusal(wanted):
            continue
        return candidate
    return None


def _label(candidate: dict[str, Any]) -> str:
    return f"{'ordered focused task' if candidate.get('focused') else 'waiting handoff'} {candidate['task']}"


def note_refusal(store: Any, slug: str, task: str, hive: str, reason: str, now_ms: int) -> None:
    """Keeps why the hub refused the task, when the next free place is kept for that task."""
    ranked = _ranking(store, slug, now_ms) or []
    if all(row["task"] != task for row in ranked):
        return
    first = _first(store, slug, ranked, now_ms)
    if first and first["task"] == task:
        row = {"task": task, "hive": hive, "reason": reason, "at": now_ms}
        store.redis.set(store.key(slug, REFUSAL), json.dumps(row), px=REFUSAL_MS)


def refusal(store: Any, slug: str, task: str, since: int) -> str:
    """The hive and reason of the task's last kept refusal at or after ``since``; empty without one."""
    raw = store.redis.get(store.key(slug, REFUSAL))
    row: dict[str, Any] = json.loads(raw) if raw else {}
    return f"{row['hive']}: {row['reason']}" if row.get("task") == task and row["at"] >= since else ""


def keeper(store: Any, slug: str, now_ms: int, since: int) -> str:
    """The task the next free place is kept for and why it gets none; empty when no place is kept."""
    if not hold_expiry.live(store.redis, HOLD):
        return ""
    first = _first(store, slug, _ranking(store, slug, now_ms) or [], now_ms)
    if first is None:
        return ""
    refused = refusal(store, slug, first["task"], since)
    why = f"last refused on {refused}" if refused else "which no hive asked for"
    return f"The next free place is kept for {_label(first)}, {why}"


def started(store: Any, slug: str, request: seat_priority.Request) -> None:
    seat_priority.forget(store.redis, f"swarm:{slug}", request.identity)


def master_settled(store: Any, slug: str, agent: AgentRecord, *, seated: bool) -> None:
    is_lead = cast(Callable[[str, AgentRecord], bool], master_seats.is_lead)
    if not is_lead(slug, agent):
        return
    names = {agent.name}
    if seated:
        names.update(record.name for record in store.agents(slug) if is_lead(slug, record))
        history = (json.loads(row) for row in store.redis.lrange(store.key(slug, "history"), 0, -1))
        names.update(
            row["name"]
            for row in history
            if row.get("lane") == MASTER and row.get("seat", "") in ("", seat_address(slug, MASTER))
        )
        if store.seats.occupant(seat_address(slug, MASTER)).occupant != agent.name:
            return
    for name in names:
        member = f"{slug}/{name}"
        seat_priority.forget_owner(store.redis, member, known=("hive:root", f"swarm:{slug}"))
        seat_priority.forget_owner(store.redis, f"{slug}/{MASTER}", member=member)
