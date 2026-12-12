"""One slave seat per live master seat: launched, resumed and retired alongside its master.

Pairing is positional: bare seat `master` pairs with `slave`, `master-N` pairs with `slave-N`. A slave never counts
as a master seat (`scripts.swarm_v2.masters.held` stays master lane only), never holds the front door, page chat,
the operator question tool or the masters channel: those stay keyed on the master lane alone.
"""

import hashlib
import json
import os
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from scripts.inbox.seats import SeatRegistry, seat_address  # pyright: ignore[reportUnknownVariableType]
from scripts.swarm import effort_range, reaper, seat_spawn
from scripts.swarm.store import MASTER, SLAVE, AgentRecord, RedisStore, SwarmConfig, SwarmError
from scripts.swarm.templates import DEFAULT_PROFILES
from scripts.swarm_ledger import ledger_alerts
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
REVIVE_SOURCE = ledger_alerts.SLAVE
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
REVIVE_EMPTY = "master seat {master} needed no respawn"
NO_WAKE = "could not wake slave {slave} for its down master seat {master}: {error}"
NO_MASTER_ALERT = "the ledger did not take the master down alert for seat {master}: {error}"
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
    actions = _watch_masters(slug, store, runtime, doc, now_ms, ledger, live_masters)
    actions += _retire_orphans(slug, store, runtime, live_masters, live_names)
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
    kept = {address for address, record in down_records(store, slug).items() if not record.get("expired")}
    actions: list[str] = []
    for agent in store.agents(slug):  # pyright: ignore[reportUnknownMemberType]
        if agent.lane != SLAVE or agent.state == "finished":
            continue
        bare = agent.seat.partition("@")[0] if agent.seat else ""
        if not is_slave_bare(bare) or master_of_slave(bare) in live_bares:
            continue
        if seat_address(slug, master_of_slave(bare)) in kept:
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
    return datetime.fromtimestamp(ms / 1000, UTC).strftime("%Y-%m-%d %H:%M UTC")


def down_records(store: RedisStore, slug: str) -> dict[str, dict[str, Any]]:
    """Each down master seat address to its episode record: since_ms, item, alerted, expired, last."""
    found: dict[str, str] = store.redis.hgetall(store.key(slug, MASTER_DOWN))  # pyright: ignore[reportUnknownMemberType]
    return {seat: json.loads(value) for seat, value in found.items()}


def _save_down(store: RedisStore, slug: str, address: str, record: dict[str, Any]) -> None:
    store.redis.hset(store.key(slug, MASTER_DOWN), address, json.dumps(record))  # pyright: ignore[reportUnknownMemberType]


def _watch_masters(
    slug: str,
    store: RedisStore,
    runtime: Any,
    doc: dict[str, Any],
    now_ms: int,
    ledger: Any,
    live_masters: dict[str, str],
) -> list[str]:
    """Open, act on and close the down episode of each configured master seat whose slave is live: wake the slave
    once, revive the master after the grace, alert on a spent budget, close the episode once the seat is held."""
    seats = masters.MasterSeats(store.redis)  # pyright: ignore[reportUnknownMemberType]
    down = set(masters.seats(slug, seats.count(slug))) - set(seats.retired(slug)) - set(live_masters)
    records = down_records(store, slug)
    actions: list[str] = []
    for address in sorted(set(records) - down):
        actions += _master_back(slug, store, ledger, address, records[address])
    live_names = runtime.live_names()
    slaves = {a.seat for a in store.agents(slug) if a.lane == SLAVE and a.name in live_names}  # pyright: ignore[reportUnknownMemberType]
    for address in sorted(down):
        if slave_seat_address(slug, address) not in slaves:
            continue
        if address not in records:
            actions.append(_wake(slug, store, address, now_ms))
        elif now_ms - records[address]["since_ms"] >= REVIVE_GRACE_MS:
            actions += _fallback(slug, store, runtime, doc, now_ms, ledger, address)
    return actions


def _wake(slug: str, store: RedisStore, address: str, now_ms: int) -> str:
    """Open the down episode of a master seat and send its slave one urgent wake item naming the revive command."""
    from scripts.inbox.store import InboxError, InboxStore
    from scripts.swarm_v2.masters_channel import SWARM

    slave = slave_seat_address(slug, address)
    item = _item_id(f"{MASTER_DOWN}:{address}", now_ms)
    _save_down(store, slug, address, {"since_ms": now_ms, "item": item, "alerted": False, "expired": False})
    try:
        InboxStore(store.redis).send(SWARM, slave, WAKE_ITEM.format(master=address, slug=slug), item_id=item)  # pyright: ignore[reportUnknownMemberType]
    except InboxError as error:
        return NO_WAKE.format(slave=slave, master=address, error=error)
    return WOKEN.format(master=address, slave=slave)


def _fallback(
    slug: str, store: RedisStore, runtime: Any, doc: dict[str, Any], now_ms: int, ledger: Any, address: str
) -> list[str]:
    """Revive a down master seat for its slave once the grace after the wake item has passed, then alert on a spent
    budget and end the revive window once the alert stands past it."""
    from scripts.tick.steps import masters as master_steps

    bare = address.partition("@")[0]
    actions = revive(
        store, slug, bare, now_ms, lambda: master_steps.respawn_seat(slug, store, runtime, bare, now_ms, doc)
    )
    actions += _alert_master(slug, store, ledger, address, now_ms)
    record = down_records(store, slug)[address]
    if record["alerted"] and now_ms - record["since_ms"] >= REVIVE_WINDOW_MS:
        _save_down(store, slug, address, {**record, "expired": True})
    return actions


def _alert_master(slug: str, store: RedisStore, ledger: Any, address: str, now_ms: int) -> list[str]:
    """Raise one ledger alert once the seat's respawn budget is spent, mailed only for the front door; a refused
    alert is raised again on the next pass."""
    from scripts.swarm.health import night_watch

    bare, record = address.partition("@")[0], down_records(store, slug)[address]
    attempts = night_watch.recent_respawns(night_watch.read(store, slug), bare, now_ms)  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
    if record["alerted"] or len(attempts) < night_watch.RESPAWNS:
        return []
    text = MASTER_LOST.format(master=address, slug=slug, attempts=len(attempts), last=record.get("last", "none"))
    try:
        if ledger is not None:
            ledger.raise_alert(slug, REVIVE_SOURCE, text, item=address)
    except (SwarmError, OSError) as error:
        return [NO_MASTER_ALERT.format(master=address, error=error)]
    _save_down(store, slug, address, {**record, "alerted": True})
    actions = [MASTER_LOST_RAISED.format(master=address)]
    if bare == MASTER:
        actions.append(_mail(store, slug, text))
    return actions


def _mail(store: RedisStore, slug: str, text: str) -> str:
    from scripts.swarm import operator_email

    subject = f"Swarm {slug}: the front door master is down"
    refused = operator_email.send(subject, text, dict(os.environ), store.config(slug).repo)  # pyright: ignore[reportUnknownMemberType]
    return f"email to the operator refused: {refused}" if refused else f"emailed the operator: {subject}"


def _master_back(slug: str, store: RedisStore, ledger: Any, address: str, record: dict[str, Any]) -> list[str]:
    """Close the down episode of a master seat that is held again or removed: its alert, then its record and its
    slave's wake item; a refused close keeps the record so the next pass closes it."""
    from scripts.inbox.store import InboxError, InboxStore
    from scripts.swarm_v2.masters_channel import SWARM

    try:
        if record["alerted"] and ledger is not None:
            ledger.close_item_alerts(slug, address, MASTER_HELD)
    except (SwarmError, OSError) as error:
        return [NO_MASTER_ALERT.format(master=address, error=error)]
    store.redis.hdel(store.key(slug, MASTER_DOWN), address)  # pyright: ignore[reportUnknownMemberType]
    actions = [MASTER_BACK.format(master=address)]
    try:
        InboxStore(store.redis).settle(record["item"], SWARM, "done", MASTER_HELD)  # pyright: ignore[reportUnknownMemberType]
    except InboxError as error:
        actions.append(NO_WAKE.format(slave=slave_seat_address(slug, address), master=address, error=error))
    return actions


def revive(store: RedisStore, slug: str, master_bare: str, now_ms: int, respawn: Callable[[], list[str]]) -> list[str]:
    """Respawn a master seat through the respawn budget the night watch shares, or name when the budget next allows."""
    from scripts.swarm.health import night_watch

    address = seat_address(slug, master_bare)
    if wait := night_watch.take_respawn(store, slug, master_bare, now_ms):
        return [REVIVE_WAITS.format(master=address, at=clock(wait))]
    actions = respawn() or [REVIVE_EMPTY.format(master=address)]
    if record := down_records(store, slug).get(address):
        _save_down(store, slug, address, {**record, "last": actions[-1]})
    return actions


def revive_target(store: RedisStore, slug: str, caller: str, seat: str | None) -> str:
    """The bare master seat a revive by caller acts on: the operator names any seat, the front door by default; a
    slave only its own paired master."""
    if caller == "operator":
        return seat or MASTER
    agent = next((a for a in store.agents(slug) if a.name == caller), None)  # pyright: ignore[reportUnknownMemberType]
    paired = master_of_slave((agent.seat or "").partition("@")[0]) if agent and agent.lane == SLAVE else ""
    if not paired or (seat and seat != paired):
        raise SwarmError(REVIVE_REFUSED)
    return paired


def revive_command(store: RedisStore, slug: str, caller: str, seat: str | None, now_ms: int, runtime: Any) -> list[str]:
    """Revive the master seat the caller may revive, under the tick lock, and return what happened."""
    from scripts.tick.steps import masters as master_steps

    target = revive_target(store, slug, caller, seat)
    return master_steps.revive_master(slug, store, runtime, now_ms, target) or [
        REVIVE_NOT_RUN.format(master=seat_address(slug, target))
    ]
