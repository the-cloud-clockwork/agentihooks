"""One slave seat per live master seat: launched, resumed and retired alongside its master.

Pairing is positional: bare seat `master` pairs with `slave`, `master-N` pairs with `slave-N`. A slave never counts
as a master seat (`scripts.swarm_v2.masters.held` stays master lane only), never holds the front door, page chat,
the operator question tool or the masters channel: those stay keyed on the master lane alone.
"""

import hashlib
import json
from collections.abc import Callable
from typing import Any

from scripts.inbox.seats import SeatRegistry, seat_address  # pyright: ignore[reportUnknownVariableType]
from scripts.swarm import effort_range, reaper, seat_spawn
from scripts.swarm.store import MASTER, SLAVE, AgentRecord, RedisStore, SwarmConfig, SwarmError
from scripts.swarm.templates import DEFAULT_PROFILES
from scripts.swarm_v2 import front_door, masters

ENDED = "stopping"
SPAWNED = "spawned slave {name} in seat {seat}"
FAILED = "slave spawn failed in seat {seat}: {error}"
RETIRED = "retired orphaned slave {name} in seat {seat}: its master seat is no longer live"
STUCK = "could not retire orphaned slave {name}, retrying next tick"
RESPAWN = "slave-respawn"
ALERT_SOURCE = "slave"
WAITING = "slave seat {seat} waits for its relaunch until {at} after {failures} failed launches"
ALERTED = "raised the slave down alert for seat {seat} and told {master}"
RECOVERED = "slave seat {seat} is live again: closed its slave down alert"
SLAVE_DOWN = "Slave seat {seat} of master {master} failed to launch {failures} times in a row: {error}"
SLAVE_DOWN_ITEM = (
    "Your slave {seat} is down after {failures} failed launches in a row: {error}. "
    "Bringing it back is your first priority."
)
NO_ALERT = "the ledger did not take the slave down alert for seat {seat}: {error}"
NO_ITEM = "could not tell {master} that slave seat {seat} is down: {error}"
LIVE_AGAIN = "The slave is live again."
MINUTE_MS = 60_000
BACKOFF_MINUTES = (1, 2, 4, 8, 15)
ALERT_AFTER = 3
MASTER_DOWN = "master-down"
REVIVE_SOURCE = "master revive"
REVIVE_WINDOW_MS = 30 * MINUTE_MS
REVIVE_GRACE_MS = 2 * MINUTE_MS
WAKE_ITEM = (
    "Your master seat {master} is down. Your first action is agentihooks swarm {slug} master revive; nothing else "
    "comes before it."
)
WOKEN = "master seat {master} is down: woke its slave {slave}"
MASTER_BACK = "master seat {master} is held again: closed its down episode"
MASTER_HELD = "The master seat is held again."
REVIVE_WAITS = "master seat {master} revive waits for its respawn budget until {at}"
REVIVE_NOT_RUN = "master seat {master} was not revived: the tick lock is held or the swarm is stopping"
REVIVE_REFUSED = "only the slave paired with a master seat or the operator revives that master"
MASTER_LOST = (
    "Master seat {master} of swarm {slug} is still down after {attempts} respawns in the last hour; last attempt: "
    "{last}"
)
MASTER_LOST_RAISED = "raised the master down alert for seat {master}"
REVIVE_RULE = (
    "When your master is down, your first action is agentihooks swarm {slug} master revive; nothing else comes "
    "before it. Only you and the operator may run it, and the tick runs it for you two minutes after it wakes you."
)


def backoff_ms(failures: int) -> int:
    """The wait before the next launch of a slave seat after its given count of consecutive failed launches."""
    return BACKOFF_MINUTES[min(max(failures, 1), len(BACKOFF_MINUTES)) - 1] * MINUTE_MS


def respawn_records(store: RedisStore, slug: str) -> dict[str, dict[str, Any]]:
    """Each slave seat address with failed launches to its backoff record: failures, next_ms, error, alerted."""
    found: dict[str, str] = store.redis.hgetall(store.key(slug, RESPAWN))  # pyright: ignore[reportUnknownMemberType]
    return {seat: json.loads(value) for seat, value in found.items()}


def _record_failure(store: RedisStore, slug: str, seat: str, error: BaseException, now_ms: int) -> None:
    record = respawn_records(store, slug).get(seat) or {"failures": 0, "since_ms": now_ms, "alerted": False}
    failures = record["failures"] + 1
    record.update(failures=failures, next_ms=now_ms + backoff_ms(failures), error=str(error))
    store.redis.hset(store.key(slug, RESPAWN), seat, json.dumps(record))  # pyright: ignore[reportUnknownMemberType]


def _item_id(seat: str, since_ms: int) -> str:
    return hashlib.sha256(f"{RESPAWN}:{seat}:{since_ms}".encode()).hexdigest()[:12]


def _alert(slug: str, store: RedisStore, ledger: Any, seat: str, master: AgentRecord) -> list[str]:
    """Raise the slave down alert and tell the paired master once per failure episode, from the third failure."""
    from scripts.inbox.store import InboxError, InboxStore
    from scripts.swarm_v2.masters_channel import SWARM

    record = respawn_records(store, slug).get(seat)
    if not record or record["failures"] < ALERT_AFTER or record["alerted"]:
        return []
    front = seat_address(slug, master_of_slave(seat.partition("@")[0]))
    record.update(alerted=True, item=_item_id(seat, record["since_ms"]))
    store.redis.hset(store.key(slug, RESPAWN), seat, json.dumps(record))  # pyright: ignore[reportUnknownMemberType]
    facts = {"seat": seat, "failures": record["failures"], "error": record["error"]}
    actions = [ALERTED.format(seat=seat, master=front)]
    try:
        if ledger is not None:
            ledger.raise_alert(slug, ALERT_SOURCE, SLAVE_DOWN.format(master=master.name, **facts), item=seat)
    except (SwarmError, OSError) as error:
        actions.append(NO_ALERT.format(seat=seat, error=error))
    try:
        InboxStore(store.redis).send(SWARM, front, SLAVE_DOWN_ITEM.format(**facts), item_id=record["item"])  # pyright: ignore[reportUnknownMemberType]
    except InboxError as error:
        actions.append(NO_ITEM.format(master=front, seat=seat, error=error))
    return actions


def _recover(
    slug: str, store: RedisStore, ledger: Any, records: dict[str, dict[str, Any]], live: set[str]
) -> list[str]:
    """Clear the backoff record of each slave seat whose slave is live, closing its alert and master item if raised."""
    from scripts.inbox.store import InboxError, InboxStore
    from scripts.swarm_v2.masters_channel import SWARM

    actions: list[str] = []
    for seat in sorted(set(records) & live):
        store.redis.hdel(store.key(slug, RESPAWN), seat)  # pyright: ignore[reportUnknownMemberType]
        if not records[seat]["alerted"]:
            continue
        try:
            if ledger is not None:
                ledger.close_item_alerts(slug, seat, LIVE_AGAIN)
        except (SwarmError, OSError) as error:
            actions.append(NO_ALERT.format(seat=seat, error=error))
        try:
            InboxStore(store.redis).settle(records[seat]["item"], SWARM, "done", LIVE_AGAIN)  # pyright: ignore[reportUnknownMemberType]
        except InboxError as error:
            actions.append(
                NO_ITEM.format(
                    master=seat_address(slug, master_of_slave(seat.partition("@")[0])), seat=seat, error=error
                )
            )
        actions.append(RECOVERED.format(seat=seat))
    return actions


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


def reroute_item(redis: Any, sender: str, address: str, *, scheduler_cron: bool = False) -> str:
    """The live slave receives master seat items except operator, slave and ordinary master messages."""
    bare, at, slug = address.partition("@")
    if not at or not _is_bare(bare, MASTER):
        return address
    if sender == "operator":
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
    return {a.seat for a in store.agents(slug) if a.lane == SLAVE and (a.state != "finished" or a.name in live_names)}  # pyright: ignore[reportUnknownMemberType]


def run(
    slug: str,
    config: SwarmConfig,
    store: RedisStore,
    runtime: Any,
    doc: dict[str, Any],
    now_ms: int,
    ledger: Any = None,
) -> list[str]:
    """Keep exactly one slave per live master seat: retire a slave whose master seat is no longer live, then launch
    one for every paired master seat still without a slave; resuming a dead slave in its own conversation runs
    through the generic dead agent pass, since a slave counts as owned the same as a master there."""
    if config.state == ENDED:
        return []
    live_names = runtime.live_names()
    live_masters = masters.held(store.redis, slug, store.agents(slug))  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
    actions = _retire_orphans(slug, store, runtime, live_masters, live_names)
    records = respawn_records(store, slug)
    live = {a.seat for a in store.agents(slug) if a.lane == SLAVE and a.name in live_names}  # pyright: ignore[reportUnknownMemberType]
    actions += _recover(slug, store, ledger, records, live)
    paired = _paired(store, slug, live_masters)
    taken = taken_slave_seats(store, slug, live_names)
    for master_bare, master_agent in sorted(paired.items()):
        slave_bare = slave_of(master_bare)
        address = seat_address(slug, slave_bare)
        if address in taken:
            continue
        if refused := seat_spawn.placed_elsewhere(  # pyright: ignore[reportUnknownMemberType]
            runtime, SLAVE, {"id": slave_bare, "seat": address, **_beside(master_agent)}
        ):
            actions.append(refused)
            continue
        if (record := records.get(address)) and now_ms < record["next_ms"]:
            actions.append(WAITING.format(seat=address, at=record["next_ms"], failures=record["failures"]))
            continue
        actions.append(_place(slug, config, store, runtime, slave_bare, master_agent, now_ms))
        actions += _alert(slug, store, ledger, address, master_agent)
    return actions


def _place(
    slug: str, config: SwarmConfig, store: RedisStore, runtime: Any, slave_bare: str, master: AgentRecord, now_ms: int
) -> str:
    from scripts.swarm import tick

    front = launch_front(slug, MASTER, master.seat or seat_address(slug, master_of_slave(slave_bare)))

    def prepare(record: AgentRecord) -> dict[str, Any]:
        task: dict[str, Any] = {
            "id": slave_bare,
            "title": f"slave of master {master.name}",
            "handoff": store.handoff(slug, slave_bare),  # pyright: ignore[reportUnknownMemberType]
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
        store.drop_agent(slug, failed.record.name)  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
        _record_failure(store, slug, failed.record.seat, failed.error, now_ms)  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
        return FAILED.format(seat=failed.record.seat, error=failed.error)  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
    record = tick.placed_record(store.execution_occupants(slug).get(record.seat, record), placed)
    store.put_agent(slug, record)  # pyright: ignore[reportUnknownMemberType]
    store.clear_handoff(slug, slave_bare)  # pyright: ignore[reportUnknownMemberType]
    from scripts.swarm import seat_crons

    seat_crons.on_slave_placed(slug, record.seat, seat_address(slug, master_of_slave(slave_bare)))
    return SPAWNED.format(name=record.name, seat=record.seat)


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


def clock(ms: int) -> str:
    """A respawn budget time in plain UTC for a refused revive."""
    raise NotImplementedError(ms)


def down_records(store: RedisStore, slug: str) -> dict[str, dict[str, Any]]:
    """Each down master seat address to its episode record: since_ms, item, alerted, expired, last."""
    raise NotImplementedError(slug)


def revive(store: RedisStore, slug: str, master_bare: str, now_ms: int, respawn: Callable[[], list[str]]) -> list[str]:
    """Respawn a master seat through the respawn budget the night watch shares, or name when the budget next allows."""
    raise NotImplementedError(master_bare)


def revive_target(store: RedisStore, slug: str, caller: str, seat: str | None) -> str:
    """The bare master seat a revive by caller acts on: the operator names any seat, the front door by default; a
    slave only its own paired master."""
    raise NotImplementedError(caller)


def revive_command(store: RedisStore, slug: str, caller: str, seat: str | None, now_ms: int, runtime: Any) -> list[str]:
    """Revive the master seat the caller may revive, under the tick lock, and return what happened."""
    raise NotImplementedError(caller)
