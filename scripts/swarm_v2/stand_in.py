"""The stand in record: which master seat of a swarm acts as front door while the front door's hive is gone.

With no record open the front door acts. Every write compares the epoch and raises it, and a close keeps it, so a writer
that read an older record never wins. front_door.holds stays the question of who sits in the front door seat.
"""

import argparse
import json
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from scripts.hive.join_report import host
from scripts.inbox.record_step import step
from scripts.inbox.seats import is_seat, seat_address
from scripts.swarm.store import MASTER, PREFIX, SLAVE, AgentRecord, RedisStore, SwarmConfig
from scripts.swarm_v2 import masters

if TYPE_CHECKING:
    from scripts.inbox.record_store import Commands
    from scripts.inbox.store import Item

ACTING, RETURNING = "acting", "returning"
WORKING = "working"
HISTORY_KEPT = 100
NOTE = "front-door-note:"
STANDS_IN = "{acting} stands in for {seat}"
RETURNED = "{seat} has its duties back"
TAKER = "swarm"


@dataclass(frozen=True)
class StandIn:
    """The record of a swarm; without a state it is closed and says only its epoch and since when it is."""

    seat: str = ""
    hive: str = ""
    home: str = ""
    epoch: int = 0
    state: str = ""
    opened_at: int = 0
    since: int = 0
    reason: str = ""
    returning_at: int = 0


class Candidate(NamedTuple):
    """A master seat that can stand in and the hive it runs on."""

    seat: str
    hive: str


def _key(slug: str) -> str:
    return f"{PREFIX}:{slug}:stand-in"


def _history_key(slug: str) -> str:
    return f"{PREFIX}:{slug}:stand-in-history"


def _parsed(raw: str | None) -> StandIn:
    return StandIn(**json.loads(raw)) if raw else StandIn()


def current(redis: Any, slug: str) -> StandIn:
    return _parsed(redis.get(_key(slug)))


def history(redis: Any, slug: str) -> list[dict[str, Any]]:
    """Who acted from when on, oldest first: the seat, its hive, the epoch and the time."""
    return [json.loads(row) for row in redis.lrange(_history_key(slug), 0, -1)]


def acting_seat(redis: Any, slug: str) -> str:
    return _seat(slug, current(redis, slug))


def _seat(slug: str, record: StandIn) -> str:
    return record.seat if record.state else seat_address(slug, MASTER)


def acts(redis: Any, slug: str, seat: str) -> bool:
    """Whether the seat does the front door's duties now. A master with no seat counts as the front door."""
    return (seat or seat_address(slug, MASTER)) == acting_seat(redis, slug)


def _write(redis: Any, slug: str, epoch: int, states: tuple[str, ...], change: Callable[[StandIn], StandIn]) -> bool:
    """Store the changed record at the next epoch while it still is at epoch and in one of states; whether it did. A
    change of who acts adds its line to the history in the same step."""
    key, lines = _key(slug), _history_key(slug)

    def body(commands: "Commands") -> bool:
        held = _parsed(commands.get(key))
        if held.epoch != epoch or held.state not in states:
            return False
        changed = replace(change(held), epoch=epoch + 1)
        commands.set(key, json.dumps(asdict(changed)))
        if changed.state != RETURNING:
            hive = changed.hive if changed.state else held.home
            line = {"seat": _seat(slug, changed), "hive": hive, "epoch": changed.epoch, "at": changed.since}
            commands.rpush(lines, json.dumps(line))
            commands.ltrim(lines, -HISTORY_KEPT, -1)
        return True

    return step(redis, body, (key, lines))


def open_record(redis: Any, slug: str, epoch: int, to: Candidate, home_hive: str, reason: str, now_ms: int) -> bool:
    opened = StandIn(to.seat, to.hive, home_hive, state=ACTING, opened_at=now_ms, since=now_ms, reason=reason)
    return _write(redis, slug, epoch, ("",), lambda _: opened)


def pass_on(redis: Any, slug: str, epoch: int, to: Candidate, now_ms: int) -> bool:
    """Another seat takes over the duties of a stand in whose own hive is gone, also while they were returning."""
    return _write(
        redis,
        slug,
        epoch,
        (ACTING, RETURNING),
        lambda held: replace(held, seat=to.seat, hive=to.hive, state=ACTING, since=now_ms, returning_at=0),
    )


def mark_returning(redis: Any, slug: str, epoch: int, now_ms: int | None = None) -> bool:
    """The duties are on their way back; the stand in acts until the close."""
    at = int(time.time() * 1000) if now_ms is None else now_ms
    return _write(redis, slug, epoch, (ACTING,), lambda held: replace(held, state=RETURNING, returning_at=at))


def close_record(redis: Any, slug: str, epoch: int, now_ms: int) -> bool:
    return _write(redis, slug, epoch, (ACTING, RETURNING), lambda _: StandIn(since=now_ms))


def take_mail(store: RedisStore, slug: str) -> list[str]:
    """Move the open items of the front door seat, its slave seat and the sessions in them to the acting pair, pending
    again, and return their ids. A note for the front door and a notice for one life stay. With no record, and on a
    second run, nothing moves."""
    from scripts.inbox.store import InboxStore
    from scripts.swarm_v2 import slave_seats

    if not current(store.redis, slug).state:
        return []
    moved: list[str] = []
    for seat in (seat_address(slug, MASTER), seat_address(slug, SLAVE)):
        to = slave_seats.mail_seat(store.redis, seat)
        reason = STANDS_IN.format(acting=to, seat=seat)
        addresses = [address for address in (seat, store.seats.occupants([seat])[seat].occupant) if address]
        for inbox in InboxStore(store.redis).worlds():
            for item in (item for address in addresses for item in inbox.open_items(address)):
                if not _stays(item) and inbox.redirect(item.id, TAKER, to, reason, expected_address=item.address):
                    moved.append(item.id)
    return moved


def return_mail(store: RedisStore, slug: str) -> list[str] | None:
    """Move the open items that came from the front door seat or its slave seat back to that seat, pending again, and
    return their ids; None while a progress email is being sent, which holds the return for at most its lock time.
    Nothing moves while the stand in still acts, and on a second run. Until the close the acting pair gets new items,
    so a run after the close brings those back too."""
    from scripts.inbox.store import InboxStore
    from scripts.swarm_v2 import slave_seats

    record = current(store.redis, slug)
    if record.state == ACTING:
        return []
    if record.state and _mail_in_flight(store, slug, record):
        return None
    homes = (seat_address(slug, MASTER), seat_address(slug, SLAVE))
    acted = {line["seat"] for line in history(store.redis, slug)} - {homes[0]}
    away = [seat for master in sorted(acted) for seat in (master, slave_seats.slave_seat_address(slug, master))]
    moved: list[str] = []
    for inbox in InboxStore(store.redis).worlds():
        items = [item for seat in away for item in inbox.open_items(seat) if not _stays(item)]
        ids = [item.id for item in items]
        entries: dict[str, list[dict[str, Any]]] = inbox.histories(ids)  # pyright: ignore[reportUnknownMemberType]
        for item in items:
            to = _origin(entries[item.id], homes)
            if to and inbox.redirect(item.id, TAKER, to, RETURNED.format(seat=to), expected_address=item.address):
                moved.append(item.id)
    return moved


def _mail_in_flight(store: RedisStore, slug: str, record: StandIn) -> bool:
    from scripts.swarm import progress_email

    now = time.time()
    mail = progress_email.read(store, Path(store.config(slug).repo).name, Path.home())
    waited_s = now - record.returning_at / 1000
    return mail is not None and progress_email.locked(mail, now) and waited_s < progress_email.LOCK_S


def _origin(entries: list[dict[str, Any]], homes: tuple[str, ...]) -> str:
    """The home seat another master stood in for when the item last moved between them, '' for an item that is not
    from one or that already went back."""
    for entry in reversed(entries):
        for seat in homes:
            if entry["reason"] == RETURNED.format(seat=seat):
                return ""
            if entry["reason"].endswith(STANDS_IN.format(acting="", seat=seat)):
                return seat
    return ""


def _stays(item: "Item") -> bool:
    from scripts.hive import handoff_order
    from scripts.swarm import quota_notice

    return item.ref.startswith(NOTE) or handoff_order.is_order(item) or quota_notice.is_notice(item)


def home(store: RedisStore, config: SwarmConfig) -> str:
    """The hive the front door belongs on: the one an open record names, else the first of the master hive list, else
    the one the front door last ran on; empty when none is known."""
    record = current(store.redis, config.slug)
    if record.state:
        return record.home
    if config.master_hives:
        return config.master_hives[0]
    last = store.execution_occupants(config.slug).get(seat_address(config.slug, MASTER))
    return host(last) if last else ""


def candidate(store: RedisStore, config: SwarmConfig, now_ms: int) -> Candidate | None:
    """The lowest numbered live master seat on another beating hive than home. None when no home is known, and when that
    seat is the front door's own, which then works elsewhere and needs nobody to stand in."""
    slug, away = config.slug, home(store, config)
    if not away:
        return None
    agents = store.agents(slug)
    named = {agent.name: agent for agent in agents}
    held = masters.held(store.redis, slug, agents)  # pyright: ignore[reportUnknownMemberType]
    for seat, name in held.items():
        agent = named.get(name)
        if agent and is_seat(seat) and host(agent) != away and _live(store, agent, now_ms):
            return None if seat == seat_address(slug, MASTER) else Candidate(seat, host(agent))
    return None


def _live(store: RedisStore, agent: AgentRecord, now_ms: int) -> bool:
    """A working master with no login prompt open, on a hive that beats and whose newer reports still name it."""
    from scripts.hive import registry, reports
    from scripts.swarm import master_start

    if agent.state != WORKING or agent.input_prompt or not host(agent):
        return False
    record = registry.show(store.redis, host(agent))
    if record is None or not registry.live(record, now_ms):
        return False
    due = max(agent.started_at, agent.launched_at) + master_start.deadline_ms(agent)
    return not reports.Reports(store.redis).leaves_out(agent, due)


def line(redis: Any, slug: str) -> str:
    return _line(slug, current(redis, slug))


def _line(slug: str, record: StandIn) -> str:
    said = f"acting seat  {_seat(slug, record)}  epoch {record.epoch}"
    if not record.since:
        return f"{said}  no stand in was ever open"
    since = datetime.fromtimestamp(record.since / 1000, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    said = f"{said}  since {since}"
    if not record.state:
        return said
    returning = ", the duties are returning" if record.state == RETURNING else ""
    return f"{said}  stands in for hive {record.home}{returning}"


def status_lines(store: RedisStore, slug: str) -> list[str]:
    """The line of the acting command for swarm status, only while a record is open."""
    record = current(store.redis, slug)
    return [_line(slug, record)] if record.state else []


def command(store: RedisStore, args: argparse.Namespace) -> None:
    """agentihooks swarm SLUG acting: the seat that acts as front door, its epoch and since when."""
    print(line(store.redis, args.slug))
