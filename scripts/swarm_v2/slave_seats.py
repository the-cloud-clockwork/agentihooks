"""One slave seat per live master seat: launched, resumed and retired alongside its master.

Pairing is positional: bare seat `master` pairs with `slave`, `master-N` pairs with `slave-N`. A slave never counts
as a master seat (`scripts.swarm_v2.masters.held` stays master lane only), never holds the front door, page chat,
the operator question tool or the masters channel: those stay keyed on the master lane alone.
"""

import argparse
import hashlib
import json
import os
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from hooks.context import quota_refresh
from hooks.secrets import redact
from scripts.handoff import transfers
from scripts.inbox.seats import SeatRegistry, is_seat, seat_address  # pyright: ignore[reportUnknownVariableType]
from scripts.swarm import (
    default_models,
    effort_range,
    lane_settings,
    launch_lines,
    lease,
    master_start,
    naming,
    operator_grace,
    reaper,
    seat_spawn,
)
from scripts.swarm.store import MASTER, SLAVE, AgentRecord, RedisStore, SwarmConfig, SwarmError
from scripts.swarm.templates import DEFAULT_PROFILES
from scripts.swarm_ledger import ledger_alerts
from scripts.swarm_v2 import finished_seats, front_door, master_fence, masters, revive_requests, stand_in

ENDED = "stopping"
SETTINGS = {"slave-effort": "slave_effort", "slave-harness": "slave_harness"}
SETTING_VALUES = {"slave-effort": effort_range.SLAVE, "slave-harness": ("claude", "codex")}
SPAWNED = "spawned slave {name} in seat {seat}"
FAILED = "slave spawn failed in seat {seat}: {error}"
KEPT = "the start of slave {name} failed while its session may be running, so its record stays starting: {error}"
WAITS = "slave seat {seat} waits: {error}"
RETIRED = "retired orphaned slave {name} in seat {seat}: its master seat is no longer live"
STUCK = "could not retire orphaned slave {name}, retrying next tick"
ORPHANED = "slave launch refused in seat {seat}: master {master} no longer holds its seat"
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
RAISED, TOLD, FRESH = "raised", "told", "fresh"
CLOCK = "%Y-%m-%d %H:%M:%S UTC"
MASTER_DOWN = "master-down"
UNSENT = "unsent"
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
REVIVE_RETIRING = "master seat {master} is retiring as the swarm shrinks, so it is not revived"
NO_WAKE = "could not wake slave {slave} for its down master seat {master}: {error}"
NO_MASTER_ALERT = "the ledger did not take the master down alert for seat {master}: {error}"
REVIVE_NOT_RUN = "master seat {master} was not revived: the swarm is stopping"
REVIVE_NEXT_PASS = (
    "master seat {master} revive handed to the next pass of the tick: a running pass or another controller holds the "
    "swarm now"
)
REVIVE_HANDED = (
    "master seat {master} revive handed to the controller on {host}, which leads this swarm and respawns the seat in "
    "its next pass"
)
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
    record.update(failures=failures, next_ms=now_ms + backoff_ms(failures), error=redact(str(error), mode="strict"))
    record[FRESH] = True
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
    if not record or not record.get(FRESH):
        return []
    record[FRESH] = False
    if record["failures"] < ALERT_AFTER or (record.get(RAISED) and record.get(TOLD)):
        _keep(store, slug, seat, record)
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
    for page chat or operator authority."""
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


def home_seat(redis: Any, address: str) -> str:
    """The front door seat or its slave seat that address names, itself or as a session of it; '' for any other."""
    seat = SeatRegistry(redis).known_seat(address) if naming.NAME_RE.fullmatch(address) else address
    bare, at, _ = seat.partition("@")
    return seat if at and bare in (MASTER, SLAVE) else ""


def sets_lanes(name: str, connect: Callable[[], Any]) -> bool:
    """Whether the agent sets swarm lanes, their settings and the lane of a task or phase alike: a master, or the slave
    on the front door's own seat, which holds its master's authority for the routine work of the swarm."""
    lane = naming.lane_of(name)
    return lane == MASTER or (lane == SLAVE and bool(home_seat(connect(), name)))


def check_lane_setter(store: RedisStore, by: str) -> None:
    """Refuse a write of the lane settings by a master or slave of the swarm that sets no lanes."""
    if by != naming.OPERATOR and not sets_lanes(by, lambda: store.redis):
        raise SwarmError(lane_settings.REFUSED)


def mail_seat(redis: Any, seat: str) -> str:
    """The seat that gets the mail of a home seat: while another master stands in, that master for the front door seat,
    and for its slave seat the slave beside that master or, with none live there, the master; else the seat itself."""
    bare, _, slug = seat.partition("@")
    record = stand_in.current(redis, slug)
    if not record.state:
        return seat
    beside = slave_seat_address(slug, record.seat)
    return beside if bare == SLAVE and _seated(redis, slug, beside) else record.seat


def _acting(redis: Any, sender: str, address: str, ref: str) -> str:
    """Where an item goes before the rules of reroute_item; a quota order is for one session, and a note the acting
    pair marks for the front door waits at its seat."""
    lane = address.partition("@")[0]
    if not (_is_bare(lane, MASTER) or _is_bare(lane, SLAVE)) or ref.startswith(quota_refresh.ORDER):
        return address
    seat = home_seat(redis, address)
    to = mail_seat(redis, seat) if seat else address
    if to in (seat, address):
        return address
    if ref.startswith(stand_in.NOTE):
        slug = seat.partition("@")[2]
        master = stand_in.acting_seat(redis, slug)
        if (SeatRegistry(redis).seat_of(sender) or sender) in (master, slave_seat_address(slug, master)):
            return address
    return to


def stands_in(redis: Any, address: str, to: str) -> str:
    """The words in the history of an item for address that reached to, a seat that stands in for it; '' for an item
    that kept its pair."""
    seat = home_seat(redis, address) if address != to else ""
    if not seat or to.partition("@")[0] in (MASTER, SLAVE):
        return ""
    return stand_in.STANDS_IN.format(acting=to, seat=seat)


def master_seat(redis: Any, address: str) -> str:
    """The master seat an address names: itself, or the seat a session of that name held last; '' for any other."""
    seat = address if is_seat(address) else SeatRegistry(redis).known_seat(address)
    return seat if slave_of(seat.partition("@")[0]) else ""


def asking_seat(redis: Any, sender: str) -> str:
    """The seat an answer to a master's own message goes back to, while a live agent sits there and no other master
    stands in for it; '' leaves the answer to reroute_item."""
    seat = master_seat(redis, sender)
    if not seat or (home_seat(redis, seat) and mail_seat(redis, seat) != seat):
        return ""
    return seat if _seated(redis, seat.partition("@")[2], seat) else ""


def reroute_item(redis: Any, sender: str, address: str, *, scheduler_cron: bool = False, ref: str = "") -> str:
    """The live slave receives master seat items except operator, slave and ordinary master messages and the safety
    nudge, the master's own timer; a slave seat item from anyone but the operator, a master or a slave goes to its
    master seat while no slave is live there. A slave session name is no seat: while the session is live or has never
    held a seat it keeps the item, and once it is gone the item goes by the seat it held. All of it holds for the
    acting pair first while another master stands in for the front door."""
    address = _acting(redis, sender, address, ref)
    bare, at, slug = address.partition("@")
    sender_bare = sender.partition("@")[0]
    if at and _is_bare(bare, SLAVE):
        agent = sender == "operator" or _is_bare(sender_bare, MASTER) or _is_bare(sender_bare, SLAVE)
        if agent:
            return address
        if naming.NAME_RE.fullmatch(address):
            held = SeatRegistry(redis).known_seat(address)
            if not held or _live(redis, held.partition("@")[2], address):
                return address
            address = held
            bare, _, slug = held.partition("@")
        return address if _seated(redis, slug, address) else seat_address(slug, master_of_slave(bare))
    if not at or not _is_bare(bare, MASTER):
        return address
    if sender == "operator" or ref.startswith("inbox-escalation:"):
        return address
    from scripts.swarm import seat_crons

    if scheduler_cron and sender == seat_crons.SAFETY_OWNER:
        return address
    if (_is_bare(sender_bare, MASTER) and not scheduler_cron) or _is_bare(sender_bare, SLAVE):
        return address
    slave = seat_address(slug, slave_of(bare))
    return slave if _seated(redis, slug, slave) else address


def _seated(redis: Any, slug: str, seat: str) -> bool:
    """Whether a live agent occupies the seat."""
    occupant = SeatRegistry(redis).occupant(seat).occupant  # pyright: ignore[reportUnknownMemberType]
    return _live(redis, slug, occupant)


def _live(redis: Any, slug: str, name: str) -> bool:
    """Whether the swarm holds a record of the agent that is neither finished nor ended."""
    return any(
        agent.name == name and agent.state not in ("finished", "ended")
        for agent in RedisStore(redis).agents(slug)  # pyright: ignore[reportUnknownMemberType]
    )


def slave_seat_address(slug: str, master_address: str) -> str:
    """The slave seat address pairing with a master seat address, '' off a master seat address."""
    bare = slave_of(master_address.partition("@")[0])
    return seat_address(slug, bare) if bare else ""


def _launch_assignment(master: AgentRecord, config: SwarmConfig) -> dict[str, Any]:
    """The slave's launch assignment: the master profile at the swarm's slave effort, on the slave harness setting or
    else its master's harness, with the master's model and account only while it runs the master's harness."""
    harness = config.slave_harness or master.harness
    same = harness == master.harness
    return {
        "harness": harness,
        "profile": DEFAULT_PROFILES[SLAVE],
        "model": master.model if same else default_models.model(config, harness),
        "effort": config.slave_effort,
        "account": master.account if same else "",
    }


def setting(key: str, value: str) -> str:
    """A slave effort or slave harness setting value, or a SwarmError naming what the setting takes."""
    if value not in SETTING_VALUES[key]:
        raise SwarmError(f"{key} takes {' or '.join(SETTING_VALUES[key])}")
    return value


def _title(master: str) -> str:
    return f"slave of master {master}"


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
    return held | seat_launch.reserved(store, slug)  # pyright: ignore[reportUnknownMemberType]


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
    return launch_lines.reporting(
        store, slug, SLAVE, lambda: _keep_seats(slug, config, store, runtime, doc, now_ms, ledger)
    )


def _keep_seats(
    slug: str, config: SwarmConfig, store: RedisStore, runtime: Any, doc: dict[str, Any], now_ms: int, ledger: Any
) -> list[str]:
    from scripts.swarm import seat_launch

    actions: list[str] = []
    live_names = runtime.live_names()
    live_masters = masters.held(store.redis, slug, store.agents(slug))  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
    live_masters = operator_grace.seats(store, slug, live_names, now_ms) | live_masters
    actions += _serve_requests(slug, store, runtime, doc, now_ms, live_masters)
    actions += _watch_masters(slug, store, runtime, doc, now_ms, ledger, live_masters)
    actions += _retire_orphans(slug, store, runtime, live_masters, live_names)
    records = respawn_records(store, slug)
    live_bares = {address.partition("@")[0] for address in live_masters}
    done = {seat: MASTER_GONE for seat in records if master_of_slave(seat.partition("@")[0]) not in live_bares}
    done |= {a.seat: LIVE_AGAIN for a in store.agents(slug) if a.lane == SLAVE and a.name in live_names}  # pyright: ignore[reportUnknownMemberType]
    actions += _settle(slug, store, ledger, records, done)
    paired = _paired(store, slug, live_masters)
    finished_seats.end(store, slug, runtime, [a for a in store.agents(slug) if a.lane == SLAVE], now_ms)  # pyright: ignore[reportUnknownMemberType]
    taken = taken_slave_seats(store, slug, runtime.live_names())
    for master_bare, master_agent in sorted(paired.items()):
        slave_bare = slave_of(master_bare)
        address = seat_address(slug, slave_bare)
        if address in taken:
            from scripts.swarm import seat_crons

            seat_crons.on_slave_placed(slug, address)
            continue
        actions += _alert(slug, store, ledger, address, master_agent)
        if (record := records.get(address)) and now_ms < record["next_ms"]:
            actions.append(WAITING.format(seat=address, at=clock(record["next_ms"]), failures=record["failures"]))
            continue
        claim = seat_launch.SeatClaim(
            SLAVE, slave_bare, {"title": _title(master_agent.name), "master": master_agent.name}
        )
        actions += seat_launch.start(slug, config, store, runtime, claim, now_ms)
        actions += _alert(slug, store, ledger, address, master_agent)
    return actions


def _place(
    slug: str, config: SwarmConfig, store: RedisStore, runtime: Any, slave_bare: str, master: AgentRecord, now_ms: int
) -> tuple[str, bool]:
    from scripts.swarm import tick

    def prepare(record: AgentRecord) -> dict[str, Any]:
        transfer: dict[str, Any] | None = transfers.attach(store, slug, record, seat=record.seat)
        task: dict[str, Any] = {
            "id": slave_bare,
            "title": _title(master.name),
            "handoff": transfer["handoff"] if transfer and transfer["handoff"] else store.handoff(slug, slave_bare),  # pyright: ignore[reportUnknownMemberType]
            "transfer": transfer,
            "master": master.name,
            "launch_assignment": _launch_assignment(master, config),
            **_beside(master),
        }
        return tick.primed(store, slug, record.seat, task)  # pyright: ignore[reportUnknownArgumentType]

    try:
        record, placed = seat_spawn.place_seat(
            slug, config, store, runtime, seat_spawn.Seat(SLAVE, slave_bare), now_ms, prepare
        )
    except seat_spawn.SeatFailed as failed:
        from scripts.swarm.expert_seat import failure_text

        if seat_spawn.room_refused(failed.error):  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
            store.drop_agent(slug, failed.record.name)  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
            transfers.detach(store, slug, failed.record)  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
            return WAITS.format(seat=failed.record.seat, error=redact(str(failed.error), mode="strict")), False  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
        if seat_spawn.may_live(  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
            store, slug, runtime, failed.record, failed.error, failed.spawned, failed.after_ms
        ):
            return KEPT.format(name=failed.record.name, error=redact(str(failed.error), mode="strict")), False  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
        store.drop_agent(slug, failed.record.name)  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
        if failed.spawned:
            transfers.detach(store, slug, failed.record)  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
        else:
            transfers.failed(store, slug, failed.record, failure_text(failed.error))  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
        _record_failure(store, slug, failed.record.seat, failed.error, now_ms)  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
        error = redact(str(failed.error), mode="strict")
        return FAILED.format(seat=failed.record.seat, error=error), True  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
    record = tick.placed_record(store.execution_occupants(slug).get(record.seat, record), placed)
    store.put_agent(slug, record)  # pyright: ignore[reportUnknownMemberType]
    store.clear_handoff(slug, slave_bare)  # pyright: ignore[reportUnknownMemberType]
    from scripts.swarm import seat_crons

    seat_crons.on_slave_placed(slug, record.seat)
    return SPAWNED.format(name=record.name, seat=record.seat), False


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
    if refused := seat_spawn.placed_elsewhere(runtime, SLAVE, seat):  # pyright: ignore[reportUnknownMemberType]
        from scripts.swarm.tick import SpawnError

        error = SpawnError(refused)
        if not seat_spawn.room_refused(error):
            _record_failure(store, slug, seat["seat"], error, now_ms)
        return refused
    return _place(slug, config, store, runtime, slave_bare, master, now_ms)[0]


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
    front, reason = seat_address(slug, master_bare), f"its slave {slave_seat} retired"
    for inbox in InboxStore(store.redis).worlds():  # pyright: ignore[reportUnknownMemberType]
        for item in inbox.inbox(slave_seat):
            if item.state not in CLOSED:
                inbox.redirect(item.id, SWARM, front, reason, expected_address=slave_seat)


def retire_fenced(slug: str, store: RedisStore, slaves: list[AgentRecord], now_ms: int) -> None:
    """Free slaves fenced with a proven lost master, comparing each captured execution before moving its duties."""
    from scripts.swarm import seat_crons

    for agent in slaves:
        if store.drop_agent(slug, agent.name, at=now_ms, expected=agent):
            _redirect_to_master(store, slug, agent.seat, master_of_slave(agent.seat.partition("@")[0]))
            seat_crons.on_slave_retired(slug, agent.seat)


def down_records(store: RedisStore, slug: str) -> dict[str, dict[str, Any]]:
    """Each down master seat address to its episode record: since_ms, item, alerted, expired, last."""
    found: dict[str, str] = store.redis.hgetall(store.key(slug, MASTER_DOWN))  # pyright: ignore[reportUnknownMemberType]
    return {seat: json.loads(value) for seat, value in found.items()}


def _save_down(store: RedisStore, slug: str, address: str, record: dict[str, Any]) -> None:
    store.redis.hset(store.key(slug, MASTER_DOWN), address, json.dumps(record))  # pyright: ignore[reportUnknownMemberType]


def _retiring(store: RedisStore, slug: str) -> set[str]:
    """The master seats with an open ask to retire, sent as the swarm shrank."""
    return master_fence.retiring(store, slug)  # pyright: ignore[reportUnknownMemberType]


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
    once, revive the master after the grace, alert on a spent budget, close the episode once the seat is held. A seat
    whose master was killed without leaving it is down too. A seat asked to retire is not down: its master leaves as
    planned."""
    seats = masters.MasterSeats(store.redis)  # pyright: ignore[reportUnknownMemberType]
    live_names: set[str] = runtime.live_names()
    agents: list[AgentRecord] = store.agents(slug)  # pyright: ignore[reportUnknownMemberType]
    killed = {a.name for a in agents if a.lane == MASTER and master_start.killed(store, a, live_names, now_ms)}
    held = {address for address, name in live_masters.items() if name not in killed}
    down = set(masters.seats(slug, seats.count(slug))) - set(seats.retired(slug)) - held
    down -= _retiring(store, slug)
    records = down_records(store, slug)
    actions: list[str] = []
    for address in sorted(set(records) - down):
        actions += _master_back(slug, store, ledger, address, records[address])
    slaves = {a.seat for a in agents if a.lane == SLAVE and a.name in live_names}
    for address in sorted(down):
        if slave_seat_address(slug, address) not in slaves:
            continue
        record = records.get(address)
        if not record or record.get(UNSENT):
            actions.append(_wake(slug, store, address, record, now_ms))
        elif now_ms - record["since_ms"] >= REVIVE_GRACE_MS:
            actions += _fallback(slug, store, runtime, doc, now_ms, ledger, address)
    return actions


def _wake(slug: str, store: RedisStore, address: str, record: dict[str, Any] | None, now_ms: int) -> str:
    """Open the down episode of a master seat and send its slave one urgent wake item naming the revive command. The
    episode reads unsent until the item went out, so a pass stopped in between sends the same item again."""
    from scripts.inbox.store import DuplicateItem, InboxError, InboxStore
    from scripts.swarm_v2.masters_channel import SWARM

    slave, answer = slave_seat_address(slug, address), WOKEN
    item = _item_id(f"{MASTER_DOWN}:{address}", now_ms)
    record = record or {"since_ms": now_ms, "item": item, "alerted": False, "expired": False, UNSENT: True}
    _save_down(store, slug, address, record)
    error: InboxError | None = None
    try:
        InboxStore(store.redis).send(SWARM, slave, WAKE_ITEM.format(master=address, slug=slug), item_id=record["item"])  # pyright: ignore[reportUnknownMemberType]
    except DuplicateItem:
        pass
    except InboxError as refused:
        answer, error = NO_WAKE, refused
    _save_down(store, slug, address, {key: value for key, value in record.items() if key != UNSENT})
    return answer.format(slave=slave, master=address, error=error)


def _serve_requests(
    slug: str, store: RedisStore, runtime: Any, doc: dict[str, Any], now_ms: int, live_masters: dict[str, str]
) -> list[str]:
    """Revive each master seat whose revive another host handed over, with no grace, and only then drop its request; a
    seat a live master holds is left alone and spends no respawn, and one whose respawn budget is spent keeps its
    request, because a stopped pass may have spent it and respawned nobody."""
    actions: list[str] = []
    for address, asked in revive_requests.waiting(store, slug, now_ms).items():
        if live_masters.get(address) in runtime.live_names():
            actions.append(REVIVE_EMPTY.format(master=address))
        elif wait := _respawn_wait(store, slug, address.partition("@")[0], now_ms):
            actions.append(REVIVE_WAITS.format(master=address, at=clock(wait)))
            continue
        else:
            actions += _revive_in_pass(slug, store, runtime, doc, now_ms, address)
        revive_requests.served(store, slug, address, asked)
    return actions


def _respawn_wait(store: RedisStore, slug: str, master_bare: str, now_ms: int) -> int:
    """0 when the respawn budget of a master seat allows a respawn now, else the time it next does."""
    from scripts.swarm.health import night_watch

    recent = night_watch.recent_respawns(night_watch.read(store, slug), master_bare, now_ms)  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
    return night_watch.next_respawn_ms(recent, now_ms)


def _revive_in_pass(
    slug: str, store: RedisStore, runtime: Any, doc: dict[str, Any], now_ms: int, address: str
) -> list[str]:
    """Revive a master seat inside the running tick pass, which already holds the tick lock."""
    from scripts.tick.steps import masters as master_steps

    bare = address.partition("@")[0]
    return revive(store, slug, bare, now_ms, lambda: master_steps.respawn_seat(slug, store, runtime, bare, now_ms, doc))


def _fallback(
    slug: str, store: RedisStore, runtime: Any, doc: dict[str, Any], now_ms: int, ledger: Any, address: str
) -> list[str]:
    """Revive a down master seat for its slave once the grace after the wake item has passed, then alert on a spent
    budget and end the revive window once the alert stands past it."""
    actions = _revive_in_pass(slug, store, runtime, doc, now_ms, address)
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
    if ledger is None or record["alerted"] or len(attempts) < night_watch.RESPAWNS:
        return []
    text = MASTER_LOST.format(master=address, slug=slug, attempts=len(attempts), last=record.get("last", "none"))
    try:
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
    """Close the down episode of a master seat that is held again or removed: its alert, its slave's wake item, then
    its record; a refused close or a pass stopped before the end keeps the record, so the next pass closes it."""
    from scripts.inbox.store import InboxError, InboxStore
    from scripts.swarm_v2.masters_channel import SWARM

    if record["alerted"] and ledger is None:
        return []
    try:
        if record["alerted"]:
            ledger.close_item_alerts(slug, address, MASTER_HELD)
    except (SwarmError, OSError) as error:
        return [NO_MASTER_ALERT.format(master=address, error=error)]
    try:
        InboxStore(store.redis).settle(record["item"], SWARM, "done", MASTER_HELD)  # pyright: ignore[reportUnknownMemberType]
    except InboxError as error:
        return [NO_WAKE.format(slave=slave_seat_address(slug, address), master=address, error=error)]
    store.redis.hdel(store.key(slug, MASTER_DOWN), address)  # pyright: ignore[reportUnknownMemberType]
    return [MASTER_BACK.format(master=address)]


def revive(store: RedisStore, slug: str, master_bare: str, now_ms: int, respawn: Callable[[], list[str]]) -> list[str]:
    """Respawn a master seat through the respawn budget the night watch shares, or name when the budget next allows; a
    seat asked to retire, or a front door a stand in holds, is left empty and spends no respawn."""
    from scripts.swarm.health import night_watch

    address = seat_address(slug, master_bare)
    if address in _retiring(store, slug):
        return [REVIVE_RETIRING.format(master=address)]
    if master_bare == MASTER and (refused := stand_in.refusal(store, slug, now_ms)):
        return [refused]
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


def _hand_over(store: RedisStore, slug: str, master_bare: str, now_ms: int, handed: str) -> str:
    """Hand the revive of a master seat to the next tick pass and answer ``handed``, unless the swarm is stopping, the
    seat is retiring or the respawn budget is spent, and say which."""
    address = seat_address(slug, master_bare)
    if store.config(slug).state in (ENDED, "stopped"):
        return REVIVE_NOT_RUN.format(master=address)
    if address in _retiring(store, slug):
        return REVIVE_RETIRING.format(master=address)
    if wait := _respawn_wait(store, slug, master_bare, now_ms):
        return REVIVE_WAITS.format(master=address, at=clock(wait))
    revive_requests.ask(store, slug, address, now_ms)
    return handed


def revive_command(store: RedisStore, slug: str, caller: str, seat: str | None, now_ms: int, runtime: Any) -> list[str]:
    """Revive the master seat the caller may revive, under the tick lock, or hand it to the host that leads the swarm,
    or to the next pass while a running one holds that lock, and return what happened."""
    from scripts.tick.steps import masters as master_steps

    target = revive_target(store, slug, caller, seat)
    address = seat_address(slug, target)
    if host := lease.led_elsewhere(store, slug):
        return [_hand_over(store, slug, target, now_ms, REVIVE_HANDED.format(master=address, host=host))]
    return master_steps.revive_master(slug, store, runtime, now_ms, target) or [
        _hand_over(store, slug, target, now_ms, REVIVE_NEXT_PASS.format(master=address))
    ]


def command(
    store: RedisStore,
    args: argparse.Namespace,
    authorize: Callable[[RedisStore, argparse.Namespace, str, frozenset[str]], str],
) -> None:
    from scripts.swarm import cli

    caller = authorize(store, args, REVIVE_REFUSED, frozenset({SLAVE}))
    runtime = cli.routed(herdr=cli.HerdrRuntime())
    print(json.dumps(revive_command(store, args.slug, caller, args.seat, cli.now_ms(), runtime)))
