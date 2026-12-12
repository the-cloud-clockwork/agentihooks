"""One slave seat per live master seat: launched, resumed and retired alongside its master.

Pairing is positional: bare seat `master` pairs with `slave`, `master-N` pairs with `slave-N`. A slave never counts
as a master seat (`scripts.swarm_v2.masters.held` stays master lane only), never holds the front door, page chat,
the operator question tool or the masters channel: those stay keyed on the master lane alone.
"""

from typing import Any

from scripts.handoff import transfers
from scripts.inbox.seats import SeatRegistry, seat_address  # pyright: ignore[reportUnknownVariableType]
from scripts.swarm import effort_range, reaper, seat_spawn
from scripts.swarm.store import MASTER, SLAVE, AgentRecord, RedisStore, SwarmConfig
from scripts.swarm.templates import DEFAULT_PROFILES
from scripts.swarm_v2 import front_door, masters

ENDED = "stopping"
SPAWNED = "spawned slave {name} in seat {seat}"
FAILED = "slave spawn failed in seat {seat}: {error}"
RETIRED = "retired orphaned slave {name} in seat {seat}: its master seat is no longer live"
STUCK = "could not retire orphaned slave {name}, retrying next tick"
ORPHANED = "slave launch refused in seat {seat}: master {master} no longer holds its seat"


def launch_front(slug: str, lane: str, seat: str) -> bool:
    """Whether a master or its paired slave launches as the front door, for launch routing and effort only; never
    for page chat or operator authority, which stays with front_door.holds."""
    if lane == SLAVE:
        return seat.partition("@")[0] == SLAVE
    return front_door.holds(slug, seat)


def slave_of(master_seat: str) -> str:
    """The bare slave seat label pairing with a bare master seat label, '' off a master seat."""
    if master_seat == MASTER:
        return SLAVE
    if master_seat.startswith(f"{MASTER}-"):
        return f"{SLAVE}{master_seat.removeprefix(MASTER)}"
    return ""


def master_of_slave(slave_seat: str) -> str:
    """The bare master seat label a bare slave seat label pairs with, '' off a slave seat."""
    if slave_seat == SLAVE:
        return MASTER
    if slave_seat.startswith(f"{SLAVE}-"):
        return f"{MASTER}{slave_seat.removeprefix(SLAVE)}"
    return ""


def is_slave_bare(bare: str) -> bool:
    return bare == SLAVE or bare.startswith(f"{SLAVE}-")


def _is_bare(bare: str, lane: str) -> bool:
    return bare == lane or bare.startswith(f"{lane}-")


def reroute_item(redis: Any, sender: str, address: str, *, scheduler_cron: bool = False, ref: str = "") -> str:
    """The live slave receives master seat items except operator, slave and ordinary master messages."""
    bare, at, slug = address.partition("@")
    if not at or not _is_bare(bare, MASTER):
        return address
    if sender == "operator" or ref.startswith("inbox-escalation:"):
        return address
    sender_bare = sender.partition("@")[0]
    if (_is_bare(sender_bare, MASTER) and not scheduler_cron) or _is_bare(sender_bare, SLAVE):
        return address
    slave_bare = slave_of(bare)
    occupant = SeatRegistry(redis).occupant(seat_address(slug, slave_bare)).occupant  # pyright: ignore[reportUnknownMemberType]
    live = any(
        agent.name == occupant and agent.state not in ("finished", "ended")
        for agent in RedisStore(redis).agents(slug)  # pyright: ignore[reportUnknownMemberType]
    )
    return seat_address(slug, slave_bare) if live else address


def slave_seat_address(slug: str, master_address: str) -> str:
    """The slave seat address pairing with a master seat address, '' off a master seat address."""
    bare = slave_of(master_address.partition("@")[0])
    return seat_address(slug, bare) if bare else ""


def _launch_assignment(master: AgentRecord, front: bool) -> dict[str, Any]:
    """The slave's launch assignment, cloned from its master: same harness, model and account, the master's own
    effort range by front door status, and the master profile."""
    return {
        "harness": master.harness,
        "profile": DEFAULT_PROFILES[SLAVE],
        "model": master.model,
        "effort": effort_range.master(front)[0],
        "account": master.account,
    }


def _beside(master: AgentRecord) -> dict[str, str]:
    """The hive pin that places a slave on the hive its master runs on, empty when the master names no hive."""
    return {"hive": master.hive} if master.hive else {}


def _paired(store: RedisStore, slug: str, live_masters: dict[str, str]) -> dict[str, AgentRecord]:
    """Each live master seat's bare label to its occupant's record, for an occupant that has already launched."""
    records = {agent.name: agent for agent in store.agents(slug)}  # pyright: ignore[reportUnknownMemberType]
    found: dict[str, AgentRecord] = {}
    for address, name in live_masters.items():
        agent = records.get(name)
        if agent is not None and agent.harness and agent.model and agent.effort:
            found[address.partition("@")[0]] = agent
    return found


def taken_slave_seats(store: RedisStore, slug: str, live_names: set[str]) -> set[str]:
    from scripts.swarm import seat_launch

    held = {a.seat for a in store.agents(slug) if a.lane == SLAVE and (a.state != "finished" or a.name in live_names)}  # pyright: ignore[reportUnknownMemberType]
    return held | seat_launch.reserved(store, slug)


def run(slug: str, config: SwarmConfig, store: RedisStore, runtime: Any, doc: dict[str, Any], now_ms: int) -> list[str]:
    """Keep exactly one slave per live master seat: retire a slave whose master seat is no longer live, then launch
    one for every paired master seat still without a slave; resuming a dead slave in its own conversation runs
    through the generic dead agent pass, since a slave counts as owned the same as a master there."""
    from scripts.swarm import seat_launch

    if config.state == ENDED:
        return []
    actions = seat_launch.results(store, slug, SLAVE)
    live_names = runtime.live_names()
    live_masters = masters.held(store.redis, slug, store.agents(slug))  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
    actions += _retire_orphans(slug, store, runtime, live_masters, live_names)
    paired = _paired(store, slug, live_masters)
    taken = taken_slave_seats(store, slug, live_names)
    for master_bare, master_agent in sorted(paired.items()):
        slave_bare = slave_of(master_bare)
        address = seat_address(slug, slave_bare)
        if address in taken:
            from scripts.swarm import seat_crons

            seat_crons.on_slave_placed(slug, address, seat_address(slug, master_bare))
            continue
        if refused := seat_spawn.placed_elsewhere(  # pyright: ignore[reportUnknownMemberType]
            runtime, SLAVE, {"id": slave_bare, "seat": address, **_beside(master_agent)}
        ):
            actions.append(refused)
            continue
        if refused := seat_spawn.no_slot(config, runtime, SLAVE):  # pyright: ignore[reportUnknownMemberType]
            actions.append(refused)
            continue
        claim = seat_launch.SeatClaim(SLAVE, slave_bare, {"master": master_agent.name})
        actions += seat_launch.start(slug, config, store, runtime, claim, now_ms)
    return actions


def _place(
    slug: str, config: SwarmConfig, store: RedisStore, runtime: Any, slave_bare: str, master: AgentRecord, now_ms: int
) -> str:
    from scripts.swarm import tick

    front = launch_front(slug, MASTER, master.seat or seat_address(slug, master_of_slave(slave_bare)))

    def prepare(record: AgentRecord) -> dict[str, Any]:
        transfer: dict[str, Any] | None = transfers.attach(store, slug, record, seat=record.seat)
        task: dict[str, Any] = {
            "id": slave_bare,
            "title": f"slave of master {master.name}",
            "handoff": transfer["handoff"] if transfer and transfer["handoff"] else store.handoff(slug, slave_bare),  # pyright: ignore[reportUnknownMemberType]
            "transfer": transfer,
            "master": master.name,
            "launch_assignment": _launch_assignment(master, front),
            **_beside(master),
        }
        return tick.primed(store, slug, record.seat, task)  # pyright: ignore[reportUnknownArgumentType]

    try:
        record, placed = seat_spawn.place_seat(
            slug, config, store, runtime, seat_spawn.Seat(SLAVE, slave_bare), now_ms, prepare
        )
    except seat_spawn.SeatFailed as failed:
        if seat_spawn.room_refused(failed.error):  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
            transfers.detach(store, slug, failed.record)  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
        else:
            transfers.failed(store, slug, failed.record)  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
        store.drop_agent(slug, failed.record.name)  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
        return FAILED.format(seat=failed.record.seat, error=failed.error)  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
    record = tick.placed_record(store.execution_occupants(slug).get(record.seat, record), placed)
    store.put_agent(slug, record)  # pyright: ignore[reportUnknownMemberType]
    store.clear_handoff(slug, slave_bare)  # pyright: ignore[reportUnknownMemberType]
    from scripts.swarm import seat_crons

    seat_crons.on_slave_placed(slug, record.seat, seat_address(slug, master_of_slave(slave_bare)))
    return SPAWNED.format(name=record.name, seat=record.seat)


def launch(
    slug: str,
    config: SwarmConfig,
    store: RedisStore,
    runtime: Any,
    slave_bare: str,
    payload: dict[str, Any],
    now_ms: int,
) -> str:
    """The detached child's body: place the slave only while the master the pass paired still holds its seat."""
    live_masters = masters.held(store.redis, slug, store.agents(slug))  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
    master = _paired(store, slug, live_masters).get(master_of_slave(slave_bare))
    if master is None or master.name != payload["master"]:
        return ORPHANED.format(seat=seat_address(slug, slave_bare), master=payload["master"])
    seat = {"id": slave_bare, "seat": seat_address(slug, slave_bare), **_beside(master)}
    if refused := seat_spawn.placed_elsewhere(runtime, SLAVE, seat) or seat_spawn.no_slot(config, runtime, SLAVE):  # pyright: ignore[reportUnknownMemberType]
        return refused
    return _place(slug, config, store, runtime, slave_bare, master, now_ms)


def _retire_orphans(
    slug: str, store: RedisStore, runtime: Any, live_masters: dict[str, str], live_names: set[str]
) -> list[str]:
    live_bares = {address.partition("@")[0] for address in live_masters}
    actions: list[str] = []
    for agent in store.agents(slug):  # pyright: ignore[reportUnknownMemberType]
        if agent.lane != SLAVE or agent.state == "finished":
            continue
        bare = agent.seat.partition("@")[0] if agent.seat else ""
        if not is_slave_bare(bare) or master_of_slave(bare) in live_bares:
            continue
        if agent.name in live_names and not runtime.retire(agent, homes=reaper.scratch_homes(slug, agent.task)):
            actions.append(STUCK.format(name=agent.name))
            continue
        _redirect_to_master(store, slug, agent.seat, master_of_slave(bare))
        from scripts.swarm import seat_crons

        seat_crons.on_slave_retired(slug, agent.seat)
        store.drop_agent(slug, agent.name)
        actions.append(RETIRED.format(name=agent.name, seat=agent.seat))
    return actions


def _redirect_to_master(store: RedisStore, slug: str, slave_seat: str, master_bare: str) -> None:
    from scripts.inbox.store import CLOSED, InboxStore
    from scripts.swarm_v2.masters_channel import SWARM

    if not master_bare:
        return
    inbox = InboxStore(store.redis)  # pyright: ignore[reportUnknownMemberType]
    front = seat_address(slug, master_bare)
    for item in inbox.inbox(slave_seat):
        if item.state not in CLOSED:
            inbox.redirect(item.id, SWARM, front, f"its slave {slave_seat} retired")
