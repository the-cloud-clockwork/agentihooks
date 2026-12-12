"""One slave seat per live master seat: launched, resumed and retired alongside its master.

Pairing is positional: bare seat `master` pairs with `slave`, `master-N` pairs with `slave-N`. A slave never counts
as a master seat (`scripts.swarm_v2.masters.held` stays master lane only), never holds the front door, page chat,
the operator question tool or the masters channel: those stay keyed on the master lane alone.
"""

import hashlib
import json
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from scripts.handoff import transfers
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
ALERT_SOURCE = ledger_alerts.SLAVE
WAITING = "slave seat {seat} waits for its relaunch until {at} after {failures} failed launches"
ALERTED = "raised the slave down alert for seat {seat} and told {master}"
RECOVERED = "closed the slave down alert for seat {seat}: {outcome}"
SLAVE_DOWN = "Slave seat {seat} of master {master} failed to launch {failures} times in a row: {error}"
SLAVE_DOWN_ITEM = (
    "Your slave {seat} is down after {failures} failed launches in a row: {error}. "
    "Bringing it back is your first priority."
)
NO_ALERT = "the ledger did not take the slave down alert for seat {seat}: {error}"
NO_LEDGER = "no ledger client"
NO_CLOSE = "the ledger did not close the slave down alert for seat {seat}: {error}"
NO_ITEM = "could not tell {master} that slave seat {seat} is down: {error}"
NO_SETTLE = "could not close the slave down item of {master} for seat {seat}: {error}"
LIVE_AGAIN = "The slave is live again."
MASTER_GONE = "Its master seat is no longer live."
MINUTE_MS = 60_000
BACKOFF_MINUTES = (1, 2, 4, 8, 15)
ALERT_AFTER = 3
RAISED, TOLD = "raised", "told"
CLOCK = "%Y-%m-%d %H:%M:%S UTC"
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


def clock(at_ms: int) -> str:
    """An epoch millisecond time as a UTC clock time for the tick log."""
    return datetime.fromtimestamp(at_ms / 1000, tz=UTC).strftime(CLOCK)


def respawn_records(store: RedisStore, slug: str) -> dict[str, dict[str, Any]]:
    """Each slave seat address with failed launches to its backoff record: failures, next_ms, error, and whether the
    alert is raised and the master told."""
    found: dict[str, str] = store.redis.hgetall(store.key(slug, RESPAWN))  # pyright: ignore[reportUnknownMemberType]
    return {seat: json.loads(value) for seat, value in found.items()}


def _keep(store: RedisStore, slug: str, seat: str, record: dict[str, Any]) -> None:
    store.redis.hset(store.key(slug, RESPAWN), seat, json.dumps(record))  # pyright: ignore[reportUnknownMemberType]


def _record_failure(store: RedisStore, slug: str, seat: str, error: BaseException, now_ms: int) -> None:
    record = respawn_records(store, slug).get(seat) or {"failures": 0, "since_ms": now_ms}
    failures = record["failures"] + 1
    record.update(failures=failures, next_ms=now_ms + backoff_ms(failures), error=str(error))
    _keep(store, slug, seat, record)


def _item_id(seat: str, since_ms: int) -> str:
    return hashlib.sha256(f"{RESPAWN}:{seat}:{since_ms}".encode()).hexdigest()[:12]


def _master_address(slug: str, seat: str) -> str:
    return seat_address(slug, master_of_slave(seat.partition("@")[0]))


def _raise(slug: str, ledger: Any, seat: str, text: str) -> str:
    """'' once the ledger holds the slave down alert of the seat, else why it did not take it."""
    if ledger is None:
        return NO_ALERT.format(seat=seat, error=NO_LEDGER)
    try:
        ledger.raise_alert(slug, ALERT_SOURCE, text, item=seat)
    except (SwarmError, OSError) as error:
        return NO_ALERT.format(seat=seat, error=error)
    return ""


def _close(slug: str, ledger: Any, seat: str, outcome: str) -> str:
    """'' once the ledger closed the slave down alert of the seat, else why it did not."""
    if ledger is None:
        return NO_CLOSE.format(seat=seat, error=NO_LEDGER)
    try:
        ledger.close_item_alerts(slug, seat, outcome)
    except (SwarmError, OSError) as error:
        return NO_CLOSE.format(seat=seat, error=error)
    return ""


def _tell(store: RedisStore, slug: str, seat: str, text: str, item: str) -> str:
    """'' once the paired master holds the slave down item, else why it could not be sent."""
    from scripts.inbox.store import DuplicateItem, InboxError, InboxStore
    from scripts.swarm_v2.masters_channel import SWARM

    front = _master_address(slug, seat)
    try:
        InboxStore(store.redis).send(SWARM, front, text, item_id=item)  # pyright: ignore[reportUnknownMemberType]
    except DuplicateItem:
        return ""
    except InboxError as error:
        return NO_ITEM.format(master=front, seat=seat, error=error)
    return ""


def _untell(store: RedisStore, slug: str, seat: str, item: str, outcome: str) -> str:
    """'' once the paired master's slave down item is closed, else why it could not be."""
    from scripts.inbox.store import InboxError, InboxStore
    from scripts.swarm_v2.masters_channel import SWARM

    try:
        InboxStore(store.redis).settle(item, SWARM, "done", outcome)  # pyright: ignore[reportUnknownMemberType]
    except InboxError as error:
        return NO_SETTLE.format(master=_master_address(slug, seat), seat=seat, error=error)
    return ""


def _bounded_alert(master: str, seat: str, failures: int, error: str) -> str:
    """The slave down alert text for the ledger, its error cut to leave the rest of the template inside the
    ledger's alert text budget."""
    head = SLAVE_DOWN.format(master=master, seat=seat, failures=failures, error="")
    budget = max(ledger_alerts.MAX_OUTCOME - len(head), 0)
    return SLAVE_DOWN.format(master=master, seat=seat, failures=failures, error=error[:budget])


def _alert(slug: str, store: RedisStore, ledger: Any, seat: str, master: AgentRecord) -> list[str]:
    """From the third consecutive failure, raise the slave down alert and tell the paired master, each once per
    episode and retried after each later failed launch until it succeeds."""
    record = respawn_records(store, slug).get(seat)
    if not record or record["failures"] < ALERT_AFTER or (record.get(RAISED) and record.get(TOLD)):
        return []
    facts = {"seat": seat, "failures": record["failures"], "error": record["error"]}
    record["item"] = _item_id(seat, record["since_ms"])
    errors: dict[str, str] = {}
    if not record.get(RAISED):
        errors[RAISED] = _raise(
            slug, ledger, seat, _bounded_alert(master.name, seat, record["failures"], record["error"])
        )
    if not record.get(TOLD):
        errors[TOLD] = _tell(store, slug, seat, SLAVE_DOWN_ITEM.format(**facts), record["item"])
    record.update({flag: not error for flag, error in errors.items()})
    _keep(store, slug, seat, record)
    refusals = [error for error in errors.values() if error]
    return refusals or [ALERTED.format(seat=seat, master=_master_address(slug, seat))]


def _settle(
    slug: str, store: RedisStore, ledger: Any, records: dict[str, dict[str, Any]], done: dict[str, str]
) -> list[str]:
    """Clear the backoff record of each slave seat whose episode ended, live again or its master seat gone, once its
    alert and master item are closed; a close that fails stays pending for the next pass."""
    actions: list[str] = []
    for seat in sorted(set(records) & set(done)):
        record, outcome = records[seat], done[seat]
        errors: dict[str, str] = {}
        if record.get(RAISED):
            errors[RAISED] = _close(slug, ledger, seat, outcome)
        if record.get(TOLD):
            errors[TOLD] = _untell(store, slug, seat, record["item"], outcome)
        record.update({flag: bool(error) for flag, error in errors.items()})
        if record.get(RAISED) or record.get(TOLD):
            _keep(store, slug, seat, record)
        else:
            store.redis.hdel(store.key(slug, RESPAWN), seat)  # pyright: ignore[reportUnknownMemberType]
        failed = [error for error in errors.values() if error]
        actions += failed or ([RECOVERED.format(seat=seat, outcome=outcome)] if errors else [])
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
    live_bares = {address.partition("@")[0] for address in live_masters}
    done = {seat: MASTER_GONE for seat in records if master_of_slave(seat.partition("@")[0]) not in live_bares}
    done |= {a.seat: LIVE_AGAIN for a in store.agents(slug) if a.lane == SLAVE and a.name in live_names}  # pyright: ignore[reportUnknownMemberType]
    actions += _settle(slug, store, ledger, records, done)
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
        if (record := records.get(address)) and now_ms < record["next_ms"]:
            actions.append(WAITING.format(seat=address, at=clock(record["next_ms"]), failures=record["failures"]))
            continue
        message, failed = _place(slug, config, store, runtime, slave_bare, master_agent, now_ms)
        actions.append(message)
        if failed:
            actions += _alert(slug, store, ledger, address, master_agent)
    return actions


def _place(
    slug: str, config: SwarmConfig, store: RedisStore, runtime: Any, slave_bare: str, master: AgentRecord, now_ms: int
) -> tuple[str, bool]:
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
        _record_failure(store, slug, failed.record.seat, failed.error, now_ms)  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
        return FAILED.format(seat=failed.record.seat, error=failed.error), True  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
    record = tick.placed_record(store.execution_occupants(slug).get(record.seat, record), placed)
    store.put_agent(slug, record)  # pyright: ignore[reportUnknownMemberType]
    store.clear_handoff(slug, slave_bare)  # pyright: ignore[reportUnknownMemberType]
    from scripts.swarm import seat_crons

    seat_crons.on_slave_placed(slug, record.seat, seat_address(slug, master_of_slave(slave_bare)))
    return SPAWNED.format(name=record.name, seat=record.seat), False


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
