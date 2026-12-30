"""The dispatcher's own LLM seat, `dispatcher@<slug>`, woken only on triggers the deterministic passes could not settle.

At full autonomy a trigger wakes the live seat through its inbox or, unless the swarm is paused, starts its launch in a
detached child whose result the next pass reports; below full, once every trigger closes, or once the seat left the
ledger, the seat is marked finished and the reap pass retires it. Triggers that a departed seat had received spawn no
new seat; a new trigger spawns one primed with every open trigger. A trigger is a priority the sweep left unresolved for
fifteen minutes, a bottleneck no lane rule covers named by three reports running, or a red dev holding blocked tasks,
where a focus may be worth proposing. A priority that waits on an operator decision, or that a dispatcher seat handed to
him by raising it again under its own name, is no trigger.
"""

import json
from dataclasses import replace
from typing import Any

from scripts.inbox import store as inbox_store
from scripts.inbox.seats import seat_address
from scripts.inbox.store import InboxError
from scripts.swarm import (
    bottleneck,
    capacity,
    dev_red,
    elapsed,
    hash_pages,
    launch_check,
    launch_lines,
    lifetime,
    priority_sweep,
    seat_spawn,
    stage_cover,
    templates,
)
from scripts.swarm.store import DISPATCH, FULL, AgentRecord, RedisStore

LANE = DISPATCH
SEAT = "dispatcher"
SENDER = "swarm"
STALE_MS = 15 * 60 * 1000
STREAK = "bottleneck-streak"
STREAK_MS = 2 * elapsed.PASS_MS
SENT = "dispatch-sent"
LEFT = "dispatch-left"
CLOSED = "its triggers closed"
DEPARTED = "it left the ledger"
SKIPPED = f"dispatcher launch skipped: {CLOSED}"
ENDED_STATES = ("stopping", "stopped")
WAITING = ("pending", "delivered")
PAUSED = "paused"
BOTTLENECK = "bottleneck:"
REFUSED = "dispatcher triggers are still open; settle them, or the tick ends your seat once they close:\n{lines}"
WAKE = "New dispatcher triggers in swarm {slug}:\n{lines}\nSettle each one, then tell the master what you did."
LINES = {
    "priority": "- The priority on {item} is unresolved after {minutes} minutes: {text}",
    "inbox": "- Accepted inbox work {item}: read it and reply, close with an outcome, or explicitly transfer ownership.",
    "bottleneck": "- The bottleneck report named the same share {ticks} ticks running and no lane rule covers it: {text}",
    "focus": "- Dev Tests run {run} is red and holds these blocked tasks: {text}. Propose a focus to the master if one "
    "would help.",
}


def triggers(doc: dict, now_ms: int) -> list[dict]:
    return [
        {"id": row["id"], "item": row["item"], "text": row["text"], "minutes": (now_ms - row["at"]) // 60_000}
        for row in doc.get("priorities", [])
        if now_ms - row["at"] >= STALE_MS and not priority_sweep.operator_only(doc, row)
    ]


def _routing_applied(store, slug: str, write: bool) -> bool:
    key = store.key(slug, "dispatcher-quota-lanes")
    decision = capacity.read(store, slug)
    effective = decision.get("effective", {})
    affected = json.loads(store.redis.get(key) or "{}")
    if not affected:
        affected = {
            lane: effective[lane]
            for lane, cap in decision.get("configured", {}).items()
            if effective.get(lane, cap) < cap
        }
        if affected and write:
            store.redis.set(key, json.dumps(affected))
        return False
    lanes = store.config(slug).lanes
    return all(
        lanes.get(lane, {}).get("agent", templates.AUTO) == templates.AUTO and effective.get(lane, 0) > cap
        for lane, cap in affected.items()
    )


def uncovered(store: Any, slug: str, now_ms: int, write: bool = True) -> list[dict[str, Any]]:
    key = store.key(slug, STREAK)
    previous = json.loads(store.redis.get(key) or "{}")
    found = bottleneck.read(store, slug)
    held = streak(previous, found)
    if write and held is not previous:
        store.redis.set(key, json.dumps(held))
    named = held.get("named")
    if not named or not elapsed.reached(held["at"] - _since(held), STREAK_MS) or now_ms - held["at"] > STALE_MS:
        _forget_quota_lanes(store, slug, write)
        return []
    if named != "quota":
        _forget_quota_lanes(store, slug, write)
    elif _routing_applied(store, slug, write):
        return []
    text = bottleneck.line(found, now_ms)
    return [{"id": f"{BOTTLENECK}{named}", "kind": "bottleneck", "ticks": held["ticks"], "text": text}]


def streak(previous: dict[str, Any], found: dict[str, Any]) -> dict[str, Any]:
    if not found or found.get("at") == previous.get("at"):
        return previous
    named = found["bottleneck"]
    if named != previous.get("named"):
        return {"named": named, "ticks": 1, "at": found["at"], "since": found["at"]}
    return {"named": named, "ticks": previous["ticks"] + 1, "at": found["at"], "since": _since(previous)}


def _since(held: dict[str, Any]) -> int:
    """When the named streak began; a streak older code kept without a start is anchored from its report count."""
    return held.get("since", elapsed.anchored(held["at"], held["ticks"] - 1))


def _forget_quota_lanes(store, slug: str, write: bool) -> None:
    if write:
        store.redis.delete(store.key(slug, "dispatcher-quota-lanes"))


def red_dev(store: RedisStore, slug: str, doc: dict[str, Any]) -> list[dict[str, Any]]:
    candidates = [t["id"] for t in doc.get("tasks", []) if t.get("state") == "blocked"]
    held = hash_pages.picked(store.redis, dev_red.key(slug), candidates)
    blocked = sorted(task_id for task_id in candidates if task_id in held)
    if not blocked:
        return []
    run_id = max(int(held[task_id]) for task_id in blocked)
    return [{"id": f"dev-red:{run_id}", "kind": "focus", "run": run_id, "text": ", ".join(blocked)}]


def line(trigger: dict) -> str:
    return LINES[trigger.get("kind", "priority")].format(**trigger)


def inbox_work(store: RedisStore, slug: str) -> list[dict]:
    worlds, addresses = inbox_store.InboxStore(store.redis).worlds(), _addresses(store, slug)
    items = {item.id: item for world in worlds for address in addresses for item in world.open_mail(address)}
    return [
        {"id": f"inbox:{item.id}", "kind": "inbox", "item": item.id}
        for item in items.values()
        if not item.fyi and not (item.sender == SENDER and item.text.startswith("New dispatcher triggers in swarm "))
    ]


def _addresses(store, slug: str) -> list[str]:
    return [f"{SEAT}@{slug}", *(a.name for a in store.agents(slug) if a.lane == LANE and a.state != "finished")]


def open_triggers(slug: str, config, store, doc: dict, now_ms: int, sleeping: bool, write: bool = True) -> list[dict]:
    active = config.autonomy == FULL and config.state not in ENDED_STATES and not sleeping
    if not active:
        return []
    held = [
        trigger
        for trigger in uncovered(store, slug, now_ms, write)
        if not stage_cover.covered(store, slug, doc, trigger["id"].removeprefix(BOTTLENECK), share=True, write=write)
    ]
    return triggers(doc, now_ms) + held + red_dev(store, slug, doc) + inbox_work(store, slug)


def _asleep(slug: str, store: RedisStore, doc: dict[str, Any]) -> bool:
    return lifetime.sleeping(slug, store, {task["id"]: task for task in doc["tasks"]}, write=False)


def refusal(slug: str, config: Any, store: RedisStore, doc: dict[str, Any], now_ms: int) -> str:
    found = open_triggers(slug, config, store, doc, now_ms, _asleep(slug, store, doc), write=False)
    return REFUSED.format(lines="\n".join(line(trigger) for trigger in found)) if found else ""


def run(
    slug: str,
    config: Any,
    store: RedisStore,
    runtime: Any,
    doc: dict[str, Any],
    now_ms: int,
    sleeping: bool | None = False,
) -> list[str]:
    """Settle the seat on the open triggers, asking whether the swarm sleeps when ``sleeping`` is None. The seats are
    read after the reservation, which a child drops only once its agent record is stored, so a pass never starts a
    second dispatcher beside a launch that just ended."""
    from scripts.swarm import seat_launch

    asleep = _asleep(slug, store, doc) if sleeping is None else sleeping
    found = open_triggers(slug, config, store, doc, now_ms, asleep)

    def settle() -> list[str]:
        if seat_address(slug, SEAT) in seat_launch.reserved(store, slug):
            return []
        return _settle(slug, config, store, runtime, doc, found, now_ms)

    return launch_lines.reporting(store, slug, LANE, settle)


def _settle(
    slug: str, config: Any, store: RedisStore, runtime: Any, doc: dict[str, Any], found: list[dict[str, Any]], now: int
) -> list[str]:
    from scripts.swarm import seat_launch

    seats = [a for a in store.agents(slug) if a.lane == LANE and a.state != "finished"]
    if not found:
        store.redis.delete(store.key(slug, SENT), store.key(slug, LEFT))
        return [_end(slug, store, seat) for seat in seats]
    gone = [seat for seat in seats if left(seat, doc)]
    if gone:
        if seen := set(
            hash_pages.picked(store.redis, store.key(slug, SENT), [t["id"] for t in found if t.get("kind") != "inbox"])
        ):
            store.redis.sadd(store.key(slug, LEFT), *seen)
        return [_end(slug, store, seat, DEPARTED) for seat in gone]
    if seats:
        return _wake(slug, store, seats[0], found)
    held = store.redis.smembers(store.key(slug, LEFT))
    if closed := held - {trigger["id"] for trigger in found}:
        store.redis.srem(store.key(slug, LEFT), *closed)
    if config.state == PAUSED or all(trigger["id"] in held for trigger in found):
        return []
    if refused := (
        seat_spawn.swarm_hold(slug, store, SEAT)
        or seat_spawn.placed_elsewhere(runtime, LANE, {"id": SEAT})
        or seat_spawn.no_slot(config, runtime, SEAT)
        or ("" if getattr(runtime, "hive_launch", None) is not None else seat_spawn.host_hold(slug, store, now, SEAT))
    ):
        return [refused]
    if not (live := _launch_triggers(store, slug, found)):
        return []
    claim = seat_launch.SeatClaim(LANE, SEAT, {"triggers": live})
    return seat_launch.start(slug, config, store, runtime, claim, now)


def left(seat, doc: dict) -> bool:
    members = doc.get("_meta", {}).get("members", {})
    return seat.name not in members and launch_check.joined_at(seat, doc) is not None


class _NoTriggers(Exception):
    pass


def _launch_triggers(store: RedisStore, slug: str, found: list[dict[str, Any]]) -> list[dict[str, Any]]:
    inbox = inbox_store.InboxStore(store.redis)
    owners = set(_addresses(store, slug))
    live = []
    for trigger in found:
        if trigger.get("kind") == "inbox":
            try:
                item = inbox.receiving(trigger["item"])
            except InboxError:
                continue
            if item.state not in WAITING or inbox.names.resolve(item.address) not in owners:
                continue
        live.append(trigger)
    return live


def launch(slug: str, config: Any, store: RedisStore, runtime: Any, payload: dict[str, Any], now_ms: int) -> str:
    """The detached child's body: place the dispatcher on the reserved triggers that are still open."""
    from scripts.swarm import tick

    found: list[dict[str, Any]] = payload["triggers"]

    def prepare(record: AgentRecord) -> dict[str, Any]:
        nonlocal found
        task = tick.primed(store, slug, record.seat, {"id": SEAT, "title": "Dispatch"})
        found = _launch_triggers(store, slug, found)
        if not found:
            raise _NoTriggers
        task["triggers"] = found
        return task

    try:
        record, placed = seat_spawn.place(slug, config, store, runtime, LANE, now_ms, prepare)
    except seat_spawn.SeatFailed as failed:
        store.drop_agent(slug, failed.record.name)
        if isinstance(failed.error, _NoTriggers):
            return SKIPPED
        if seat_spawn.room_refused(failed.error):
            return f"the dispatcher waits: {failed.error}"
        return f"dispatcher spawn failed: {failed.error}"
    store.put_agent(slug, tick.placed_record(record, placed))
    _sent(store, slug, found)
    move_mail_home(store, record)
    return f"spawned dispatcher {record.name} for {_count(found)}"


def move_mail_home(store: RedisStore, record: AgentRecord) -> None:
    """Runs just after launch, because the runtime picks the host inside spawn."""
    from scripts.inbox import exits

    inbox = inbox_store.InboxStore(store.redis)
    home = inbox.home_store(record.seat)
    for world in inbox.worlds():
        if world.world != home.world:
            exits._move_world_mail(world, [(record, home)])


def _wake(slug: str, store: RedisStore, seat: AgentRecord, found: list[dict[str, Any]]) -> list[str]:
    candidates = [trigger for trigger in found if trigger.get("kind") != "inbox"]
    sent = hash_pages.picked(store.redis, store.key(slug, SENT), [trigger["id"] for trigger in candidates])
    new = [trigger for trigger in candidates if trigger["id"] not in sent]
    if not new:
        return []
    lines = "\n".join(line(trigger) for trigger in new)
    inbox_store.InboxStore(store.redis).send(SENDER, seat.seat, WAKE.format(slug=slug, lines=lines))
    _sent(store, slug, new)
    return [f"woke {seat.name} with {_count(new, 'new ')}"]


def _end(slug, store, seat, why=CLOSED):
    store.put_agent(slug, replace(seat, state="finished"))
    return f"ended dispatcher {seat.name}: {why}"


def _sent(store, slug, found):
    store.redis.hset(store.key(slug, SENT), mapping={t["id"]: json.dumps(t) for t in found})


def _count(found, kind=""):
    return f"{len(found)} {kind}trigger" + ("" if len(found) == 1 else "s")
