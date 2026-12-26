"""Master seats two and up: the tick launches a master in each seat of the count that no unfinished or live master
holds, so a raised count fills its seats and a seat whose master ended is filled again."""

from collections.abc import Callable
from contextlib import ExitStack
from typing import Any

from scripts.handoff import transfers
from scripts.inbox.seats import seat_address
from scripts.inbox.store import CLOSED, InboxStore
from scripts.swarm import launch_check, launch_lines, master_lock, master_refusals, master_start, reaper, seat_spawn
from scripts.swarm.store import MASTER, AgentRecord, RedisStore, SwarmConfig
from scripts.swarm_v2 import finished_seats, master_seat_alarm, masters
from scripts.swarm_v2.masters_channel import SWARM

ENDED = "stopping"
ASSIGNMENTS = "launch-assignments"
FILL = "fill-limit"
SPAWNED = "spawned master {name} in seat {seat}"
FAILED = "master spawn failed in seat {seat}: {error}"
LEFT = "master launch skipped in seat {seat}: the seat left the master count"
TAKEN = "master launch skipped in seat {seat}: another start holds the seat"
STARTER = "master seat fill"


def run(
    slug: str,
    config: SwarmConfig,
    store: RedisStore,
    runtime: Any,
    doc: dict[str, Any],
    now_ms: int,
    limit: int | None = None,
) -> list[str]:
    """limit caps the seats filled below the count, so a seat the scaling pass is retiring stays empty."""
    if config.state == ENDED:
        return []
    seats = masters.MasterSeats(store.redis)
    stored = seats.count(slug)
    count = stored if limit is None else limit
    if count < stored:
        store.redis.hset(seats.key(slug), FILL, count)
    else:
        store.redis.hdel(seats.key(slug), FILL)
    return launch_lines.reporting(store, slug, MASTER, lambda: _fill(slug, config, store, runtime, doc, now_ms, count))


def _fill(
    slug: str, config: SwarmConfig, store: RedisStore, runtime: Any, doc: dict[str, Any], now_ms: int, count: int
) -> list[str]:
    from scripts.swarm import seat_launch

    actions = retire_stuck(slug, store, runtime, now_ms)
    numbered = [a for a in store.agents(slug) if a.lane == MASTER and not masters.is_lead(slug, a)]
    finished_seats.end(store, slug, runtime, numbered, now_ms)
    taken = taken_seats(store, slug, runtime.live_names())
    empty = [masters.seat(i) for i in range(2, count + 1) if seat_address(slug, masters.seat(i)) not in taken]
    for seat_name in empty:
        if refused := seat_spawn.placed_elsewhere(
            runtime, MASTER, {"id": seat_name, "seat": seat_address(slug, seat_name)}
        ):
            actions += master_refusals.record(store, slug, seat_name, refused, now_ms)
            continue
        if refused := seat_spawn.no_slot(config, runtime, MASTER):
            return [*actions, *master_refusals.record(store, slug, seat_name, refused, now_ms)]
        claim = seat_launch.SeatClaim(MASTER, seat_name, _assignment(store, slug, seat_name, doc))
        actions += seat_launch.start(slug, config, store, runtime, claim, now_ms)
    return actions


def stuck(slug: str, agent: AgentRecord, now_ms: int) -> bool:
    """A seat master still starting with no pane past its start deadline will never report."""
    since = agent.launched_at or agent.started_at
    return (
        agent.lane == MASTER
        and not masters.is_lead(slug, agent)
        and agent.state == "starting"
        and not agent.pane_id
        and now_ms - since >= master_start.deadline_ms(agent)
    )


def retire_stuck(slug: str, store: RedisStore, runtime: Any, now_ms: int) -> list[str]:
    """Drop each stuck seat master so its seat is filled again, and move the seat's pending items to the front door."""
    from scripts.swarm import seat_launch

    reserved = seat_launch.reserved(store, slug)
    found = [agent for agent in store.agents(slug) if stuck(slug, agent, now_ms) and agent.seat not in reserved]
    if not found:
        return []
    actions: list[str] = []
    worlds = InboxStore(store.redis).worlds()
    front = seat_address(slug, MASTER)
    for agent in found:
        if not runtime.retire(agent, homes=reaper.scratch_homes(slug, agent.task)):
            actions.append(f"could not retire stuck master {agent.name}, retrying next tick")
            continue
        reason = f"master {agent.name} never started"
        for inbox in worlds:
            for item in inbox.inbox(agent.seat):
                if item.state not in CLOSED:
                    inbox.redirect(item.id, SWARM, front, reason, expected_address=agent.seat)
        transfers.failed(store, slug, agent)
        store.drop_agent(slug, agent.name)
        actions.append(f"retired stuck master {agent.name} in seat {agent.seat}")
    return actions


def taken_seats(store: RedisStore, slug: str, live: set[str]) -> set[str]:
    from scripts.swarm import seat_launch

    held = {a.seat for a in store.agents(slug) if a.state != "finished" or a.name in live}  # pyright: ignore[reportUnknownMemberType]
    return held | seat_launch.reserved(store, slug)


def _started(store: RedisStore, slug: str, address: str) -> bool:
    """Whether an unfinished record holds the seat, read with no word from herdr so its silence stops no launch."""
    return any(a.seat == address and a.state != "finished" for a in store.agents(slug))  # pyright: ignore[reportUnknownMemberType]


def place(
    slug: str,
    config: SwarmConfig,
    store: RedisStore,
    runtime: Any,
    seat_name: str,
    now_ms: int,
    prepare: Callable[[AgentRecord], dict[str, Any]],
) -> AgentRecord:
    """The master launched in seat_name; a failed launch raises seat_spawn.SeatFailed and drops its record unless its
    session may be alive, so retire_stuck ends that session with its record."""
    from scripts.swarm import tick

    try:
        record, placed = seat_spawn.place_seat(
            slug, config, store, runtime, seat_spawn.Seat(MASTER, seat_name), now_ms, prepare
        )
    except seat_spawn.SeatFailed as failed:
        if seat_spawn.room_refused(failed.error):
            transfers.detach(store, slug, failed.record)
            store.drop_agent(slug, failed.record.name)
        elif not seat_spawn.may_live(
            store, slug, runtime, failed.record, failed.error, failed.spawned, failed.after_ms
        ):
            transfers.failed(store, slug, failed.record)
            store.drop_agent(slug, failed.record.name)
        raise
    record = tick.placed_record(store.execution_occupants(slug).get(record.seat, record), placed)
    store.put_agent(slug, record)
    launch_check.begin(store, slug, record, now_ms)
    store.clear_handoff(slug, seat_name)
    store.redis.hdel(store.key(slug, ASSIGNMENTS), seat_name)
    return record


def _assignment(store: RedisStore, slug: str, seat_name: str, doc: dict[str, Any]) -> dict[str, Any]:
    seats = masters.MasterSeats(store.redis)
    address = seat_address(slug, seat_name)
    owns = sorted(item for item, owner in seats.owners(slug, doc).items() if owner == address)
    return {"owns": owns, "masters": seats.count(slug)}


def _fill_limit(store: RedisStore, slug: str) -> int:
    seats = masters.MasterSeats(store.redis)
    count = seats.count(slug)
    return min(count, int(store.redis.hget(seats.key(slug), FILL) or count))


def launch(
    slug: str,
    config: SwarmConfig,
    store: RedisStore,
    runtime: Any,
    seat_name: str,
    payload: dict[str, Any],
    now_ms: int,
) -> str:
    """The detached child's body: place the master in seat_name with the owned items and count the pass reserved. It
    holds the master launch lock from its last look at the seat until the seat is recorded, so the launch itself never
    holds up another seat."""
    from scripts.swarm import tick

    starting = ExitStack()

    def prepare(record: AgentRecord) -> dict[str, Any]:
        starting.close()
        task = {
            "id": seat_name,
            "handoff": store.handoff(slug, seat_name),  # pyright: ignore[reportUnknownMemberType]
            "owns": payload["owns"],
            "masters": payload["masters"],
            "transfer": transfers.attach(store, slug, record, seat=record.seat),
        }
        return tick.primed(store, slug, record.seat, task)  # pyright: ignore[reportUnknownArgumentType]

    seat = {"id": seat_name, "seat": seat_address(slug, seat_name)}
    retired = masters.MasterSeats(store.redis).retired(slug)
    if seat["seat"] not in masters.seats(slug, _fill_limit(store, slug)) or seat["seat"] in retired:
        return LEFT.format(seat=seat["seat"])
    if refused := seat_spawn.placed_elsewhere(runtime, MASTER, seat) or seat_spawn.no_slot(config, runtime, MASTER):
        return master_refusals.record(store, slug, seat_name, refused, now_ms)[0]
    with starting:
        if refused := starting.enter_context(master_lock.held(store, slug, STARTER)):
            return refused
        if _started(store, slug, seat["seat"]):
            return TAKEN.format(seat=seat["seat"])
        try:
            record = place(slug, config, store, runtime, seat_name, now_ms, prepare)
        except seat_spawn.SeatFailed as failed:
            master_seat_alarm.failed(store, slug, seat_name, str(failed.error))
            return FAILED.format(seat=failed.record.seat, error=failed.error)  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
    return SPAWNED.format(name=record.name, seat=record.seat)  # pyright: ignore[reportUnknownMemberType]
