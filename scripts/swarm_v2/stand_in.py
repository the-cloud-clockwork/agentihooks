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
from typing import TYPE_CHECKING, Any, NamedTuple, cast

from scripts.hive.join_report import host
from scripts.inbox.record_step import step
from scripts.inbox.seats import is_seat, seat_address
from scripts.swarm.store import MASTER, PREFIX, SLAVE, AgentRecord, RedisStore, SwarmConfig, SwarmError
from scripts.swarm_v2 import lease_file, masters

if TYPE_CHECKING:
    from scripts.hive.placement import Home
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


class Here(NamedTuple):
    """Whether the front door may act on this machine, and why not."""

    may: bool
    why: str = ""


def _key(slug: str) -> str:
    return f"{PREFIX}:{slug}:stand-in"


def _history_key(slug: str) -> str:
    return f"{PREFIX}:{slug}:stand-in-history"


def _lease_key(slug: str) -> str:
    return f"{PREFIX}:{slug}:front-door-lease"


def _parsed(raw: str | None) -> StandIn:
    return StandIn(**json.loads(raw)) if raw else StandIn()


def current(redis: Any, slug: str) -> StandIn:
    return _parsed(redis.get(_key(slug)))


def history(redis: Any, slug: str) -> list[dict[str, Any]]:
    """Who acted from when on, oldest first: the seat, its hive, the epoch and the time."""
    return [json.loads(row) for row in redis.lrange(_history_key(slug), 0, -1)]


def acted(redis: Any, slug: str, seat: str) -> bool:
    """Whether the history names the seat; the front door is in it from the first close on."""
    return any(row["seat"] == seat for row in history(redis, slug))


def acting_seat(redis: Any, slug: str) -> str:
    return _seat(slug, current(redis, slug))


def _seat(slug: str, record: StandIn) -> str:
    return record.seat if record.state else seat_address(slug, MASTER)


def acts(redis: Any, slug: str, seat: str) -> bool:
    """Whether the seat does the front door's duties now. A master with no seat counts as the front door."""
    return (seat or seat_address(slug, MASTER)) == acting_seat(redis, slug)


def front_home(redis: Any, slug: str) -> "Home | None":
    """What placement needs to hold the front door on its home hive while a stand in acts, None while none does."""
    from scripts.hive import placement

    record = current(redis, slug)
    return placement.Home(record.home, record.seat) if record.state else None


def refusal(store: RedisStore, slug: str, now_ms: int, host: str = "") -> str:
    """Why no front door may start now, or on ``host`` when one is named: a stand in acts and the home hive is silent
    or another host. Empty when it may."""
    home = front_home(store.redis, slug)
    if home is None:
        return ""
    from scripts.hive import placement, registry

    record = registry.show(store.redis, home.hive)
    return placement.master_home_refusal([record] if record else [], [], host or home.hive, now_ms, True, home)


def seated(store: RedisStore, slug: str, live: set[str], doc: dict[str, Any]) -> str:
    """The live master that sits in the acting seat of an open record, empty when there is none."""
    from scripts.swarm import master_start

    record = current(store.redis, slug)
    if not record.state:
        return ""
    sitting = (a for a in store.agents(slug) if a.lane == MASTER and a.seat == record.seat)
    return next((agent.name for agent in sitting if master_start.seated(agent, live, doc)), "")


def end(redis: Any, slug: str, now_ms: int) -> None:
    """Close the record at whatever epoch it holds, for the operator's own replace order."""
    while (record := current(redis, slug)).state and not close_record(redis, slug, record.epoch, now_ms):
        continue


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


def mark_returning(redis: Any, slug: str, epoch: int) -> bool:
    """The duties are on their way back; the stand in acts until the close."""
    at = int(time.time() * 1000)
    return _write(redis, slug, epoch, (ACTING,), lambda held: replace(held, state=RETURNING, returning_at=at))


def close_record(redis: Any, slug: str, epoch: int, now_ms: int) -> bool:
    return _write(redis, slug, epoch, (ACTING, RETURNING), lambda _: StandIn(since=now_ms))


def checked_grace(seconds: int) -> int:
    """The master move grace, refused when its lease would end between two beats of the front door's hive."""
    if seconds < lease_file.LEAST_GRACE_S:
        raise SwarmError(f"master-move-grace counts seconds: at least {lease_file.LEAST_GRACE_S}, not {seconds}")
    return seconds


def renew_lease(redis: Any, slug: str, hive: str, lasts_s: int) -> tuple[int, str]:
    """Keep the front door's lease for its hive for lasts_s seconds of the store's own clock, unless another seat acts;
    the epoch and the acting seat it was decided on."""
    key, lease = _key(slug), _lease_key(slug)

    def body(commands: "Commands") -> tuple[int, str]:
        record = _parsed(commands.get(key))
        if not record.state:
            commands.set(lease, hive, ex=max(lasts_s, 1))
        return record.epoch, _seat(slug, record)

    return step(redis, body, (key, lease))


def leased_by(redis: Any, slug: str) -> str:
    """The hive whose front door may still act, empty once its lease has run out."""
    return redis.get(_lease_key(slug)) or ""


def may_act_here(slug: str) -> Here:
    """Whether the front door of the swarm may act on this machine now. The lease file alone answers; only without one,
    on a hive of an older release or on none, is the record read from the store."""
    front, lease = seat_address(slug, MASTER), lease_file.read(slug)
    if lease is None:
        from scripts.swarm import hook_redis

        record = current(hook_redis.client(), slug)
        epoch, acting = record.epoch, _seat(slug, record)
    else:
        epoch, acting = lease.epoch, lease.acting
    if acting != front:
        return Here(False, f"{acting} acts as front door of swarm {slug} since epoch {epoch} of the stand in record")
    if lease is None or lease_file.holds(lease):
        return Here(True)
    return Here(
        False,
        f"the hive of {front} has not renewed its front door lease for {lease.lasts_s} seconds or since this machine "
        f"started, so another master may act by now; agentihooks swarm {slug} acting names it",
    )


def take_mail(store: RedisStore, slug: str) -> list[str]:
    """Move the open items of the front door seat, its slave seat and the sessions in them to the acting pair, pending
    again, and return their ids. A note for the front door and a notice for one life stay. Nothing moves with no record,
    once the duties are returning, and on a second run. A run that finds nothing writes nothing, except the open index
    of a seat whose mail is older than that index, once."""
    from scripts.inbox.store import InboxStore
    from scripts.swarm_v2 import slave_seats

    if current(store.redis, slug).state != ACTING:
        return []
    moved: list[str] = []
    for seat in (seat_address(slug, MASTER), seat_address(slug, SLAVE)):
        to = slave_seats.mail_seat(store.redis, seat)
        reason = STANDS_IN.format(acting=to, seat=seat)
        addresses = [address for address in (seat, store.seats.occupants([seat])[seat].occupant) if address]
        for inbox in InboxStore(store.redis).worlds():
            empty = inbox.quiet(addresses)
            for item in (item for address in addresses if address not in empty for item in inbox.open_items(address)):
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
    acted = {line["seat"] for line in history(store.redis, slug)} - {seat_address(slug, MASTER)}
    away = [seat for master in sorted(acted) for seat in (master, slave_seats.slave_seat_address(slug, master))]
    moved: list[str] = []
    for inbox in InboxStore(store.redis).worlds():
        items = [item for seat in away for item in inbox.open_items(seat) if not _stays(item)]
        entries = cast(Any, inbox).histories([item.id for item in items])
        for item in items:
            to = origin(entries[item.id], slug)
            if to and inbox.redirect(item.id, TAKER, to, RETURNED.format(seat=to), expected_address=item.address):
                moved.append(item.id)
    return moved


def _mail_in_flight(store: RedisStore, slug: str, record: StandIn) -> bool:
    from scripts.swarm import progress_email

    now = time.time()
    mail = progress_email.read(store, Path(store.config(slug).repo).name, Path.home())
    waited_s = now - record.returning_at / 1000
    return mail is not None and progress_email.locked(mail, now) and waited_s < progress_email.LOCK_S


def origin(entries: list[dict[str, Any]], slug: str) -> str:
    """The home seat another master stood in for when the item last moved between them, '' for an item that is not
    from one or that already went back."""
    homes = (seat_address(slug, MASTER), seat_address(slug, SLAVE))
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
