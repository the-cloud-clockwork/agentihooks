"""The stand in record: which master seat of a swarm acts as front door while the front door's hive is gone.

With no record open the front door acts. Every write compares the epoch and raises it, and a close keeps it, so a writer
that read an older record never wins. front_door.holds stays the question of who sits in the front door seat.
"""

import argparse
import json
import time
from collections.abc import Callable
from contextlib import suppress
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
    from scripts.inbox.store import InboxStore, Item

ACTING, RETURNING = "acting", "returning"
WORKING = "working"
HISTORY_KEPT = 100
NOTE = "front-door-note:"
STANDS_IN = "{acting} stands in for {seat}"
RETURNED = "{seat} has its duties back"
TAKER = "swarm"
ENDED = (
    "{front} has its duties back since {at}. End them now: the crons, the progress email, page chat and the answers to "
    "the operator's items are the front door's again. What he types to you in your pane or on your phone you still "
    "answer there."
)
NO_EMAIL = "no progress email went out"
SUMMARY = (
    "Your duties are back. {seat} acted as front door from {opened} to {closed}: {reason}. In that time {email}, "
    "{answered} of the operator answered, and {still_open} still open at your seat and your slave's."
)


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


class HomeBeats(NamedTuple):
    """The first and the last front door beat of the home hive since the record opened, on that hive's clock."""

    opened_at: int
    first: int
    last: int


class Owed(NamedTuple):
    """What the two notes of a close say; they are owed while the record is at this epoch."""

    epoch: int
    seat: str
    opened_at: int
    closed_at: int
    reason: str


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


def _home_key(slug: str) -> str:
    return f"{PREFIX}:{slug}:front-door-home"


def _owed_key(slug: str) -> str:
    return f"{PREFIX}:{slug}:stand-in-owed"


def _empty_key(slug: str) -> str:
    return f"{PREFIX}:{slug}:stand-in-empty"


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


def keeps_record(redis: Any, slug: str, agent: AgentRecord) -> bool:
    """Whether the agent is the front door or its slave on the home hive another master stands in for, whose record
    outlasts the silence so that a session that was only cut off goes on as it is."""
    if agent.seat not in (seat_address(slug, MASTER), seat_address(slug, SLAVE)):
        return False
    record = current(redis, slug)
    return bool(record.state) and host(agent) == record.home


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


class EmptyFront(NamedTuple):
    since: int
    due: bool


def front_empty(store: RedisStore, config: SwarmConfig, live: set[str], now_ms: int) -> EmptyFront | None:
    from scripts.hive import registry
    from scripts.swarm import master_start

    slug = config.slug
    key = f"{PREFIX}:{slug}:front-seat-empty"
    hive = registry.show(store.redis, home(store, config))
    if hive is None or not registry.live(hive, now_ms):
        store.redis.delete(key)
        return None
    front = seat_address(slug, MASTER)
    agents = [
        agent
        for agent in store.agents(slug)
        if agent.lane == MASTER and agent.seat in ("", front) and agent.state != "finished"
    ]
    if any(
        _works(store, slug, agent, live, now_ms)
        or (
            master_start.beat_at(store, slug, agent) >= (agent.launched_at or agent.started_at)
            and now_ms - master_start.beat_at(store, slug, agent) < config.master_move_grace * 1000
        )
        for agent in agents
    ):
        store.redis.delete(key)
        return None
    raw, epoch = store.redis.get(key), current(store.redis, slug).epoch
    marked: dict[str, int] = json.loads(raw) if raw else {}
    if marked.get("epoch") != epoch:
        marked = {"since": now_ms, "deadline": 0, "epoch": epoch}
    deadlines = [
        (agent.launched_at or agent.started_at) + master_start.deadline_ms(agent)
        for agent in agents
        if not master_start.hooked(store, slug, agent)
        and now_ms >= (agent.launched_at or agent.started_at) + master_start.deadline_ms(agent)
    ]
    if deadlines:
        marked["deadline"] = min([at for at in [marked["deadline"], *deadlines] if at])
    store.redis.set(key, json.dumps(marked))
    due = now_ms >= marked["since"] + config.master_move_grace * 1000 or bool(marked["deadline"])
    return EmptyFront(marked["since"], due)


def empty_since(redis: Any, slug: str, record: StandIn, now_ms: int) -> int:
    """When a pass first saw the acting seat with no working master, marked now when none did since the seat took the
    duties. The mark is no field of the record, which a hive of an older release could then not read."""
    key = _empty_key(slug)
    marked = int(redis.get(key) or 0)
    if marked and marked >= record.since:
        return marked
    redis.set(key, now_ms)
    return now_ms


def seat_works(redis: Any, slug: str) -> None:
    """The acting seat has its master, so its next leave counts anew."""
    redis.delete(_empty_key(slug))


def checked_grace(seconds: int) -> int:
    """The master move grace, refused when its lease would end between two beats of the front door's hive."""
    if seconds < lease_file.LEAST_GRACE_S:
        raise SwarmError(f"master-move-grace counts seconds: at least {lease_file.LEAST_GRACE_S}, not {seconds}")
    return seconds


def renew_lease(redis: Any, slug: str, hive: str, lasts_s: int) -> tuple[int, str]:
    """Keep the front door's lease for its hive for lasts_s seconds of the store's own clock, unless another seat acts;
    the epoch and the acting seat it was decided on. While another seat acts, the beat of the home hive is marked."""
    key, lease, home = _key(slug), _lease_key(slug), _home_key(slug)

    def body(commands: "Commands") -> tuple[int, str]:
        record = _parsed(commands.get(key))
        if not record.state:
            commands.set(lease, hive, ex=max(lasts_s, 1))
        elif hive == record.home:
            now, kept = int(time.time() * 1000), commands.get(home)
            beaten = HomeBeats(**json.loads(kept)) if kept else None
            first = beaten.first if beaten and beaten.opened_at == record.opened_at else now
            marked = HomeBeats(record.opened_at, first, now)
            commands.set(home, json.dumps(marked._asdict()), ex=max(lasts_s, 1))
        return record.epoch, _seat(slug, record)

    return step(redis, body, (key, lease, home))


def leased_by(redis: Any, slug: str) -> str:
    """The hive whose front door may still act, empty once its lease has run out."""
    return redis.get(_lease_key(slug)) or ""


def may_act_here(slug: str) -> Here:
    """A local lease bounds how long home may act; the shared record can revoke it before that bound."""
    from scripts.swarm import hook_redis

    front, lease = seat_address(slug, MASTER), lease_file.read(slug)
    if lease is not None and lease.acting == front and lease_file.holds(lease):
        record = current(hook_redis.client(), slug)
        if record.state:
            return Here(False, f"{record.seat} acts as front door of swarm {slug} since epoch {record.epoch}")
    if lease is None:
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
    again, and return their ids. What a former stand in got for those seats follows the duties. A note for the front
    door and a notice for one life stay. Nothing moves with no record, once the duties are returning, and on a second
    run. A run that finds nothing writes nothing, except the open index of a seat whose mail is older than that index,
    once."""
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
    acting = acting_seat(store.redis, slug)
    for inbox, item, seat in _stood_in_for(store, slug, {seat_address(slug, MASTER), acting}):
        to = slave_seats.mail_seat(store.redis, seat)
        reason = STANDS_IN.format(acting=to, seat=seat)
        if inbox.redirect(item.id, TAKER, to, reason, expected_address=item.address):
            moved.append(item.id)
    return moved


def _stood_in_for(store: RedisStore, slug: str, but: set[str]) -> "list[tuple[InboxStore, Item, str]]":
    """The open items at each pair that ever stood in, but for the masters named, which came from a home seat, with
    that seat."""
    from scripts.inbox.store import InboxStore
    from scripts.swarm_v2 import slave_seats

    acted = {line["seat"] for line in history(store.redis, slug)} - but
    away = [seat for master in sorted(acted) for seat in (master, slave_seats.slave_seat_address(slug, master))]
    found: list[tuple[InboxStore, Item, str]] = []
    for inbox in InboxStore(store.redis).worlds() if away else ():
        items = [item for seat in away for item in inbox.open_items(seat) if not _stays(item)]
        entries = cast(Any, inbox).histories([item.id for item in items])
        found += [(inbox, item, home_seat) for item in items if (home_seat := origin(entries[item.id], slug))]
    return found


def return_mail(store: RedisStore, slug: str) -> list[str] | None:
    """Move the open items that came from the front door seat or its slave seat back to that seat, pending again, and
    return their ids; None while a progress email is being sent, which holds the return for at most its lock time.
    Nothing moves while the stand in still acts, and on a second run. Until the close the acting pair gets new items,
    so a run after the close brings those back too."""
    record = current(store.redis, slug)
    if record.state == ACTING:
        return []
    if record.state and _mail_in_flight(store, slug, record):
        return None
    moved: list[str] = []
    for inbox, item, to in _stood_in_for(store, slug, {seat_address(slug, MASTER)}):
        if inbox.redirect(item.id, TAKER, to, RETURNED.format(seat=to), expected_address=item.address):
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


def give_back(slug: str, config: SwarmConfig, store: RedisStore, runtime: Any, now_ms: int) -> list[str]:
    """Close the record once the home hive beats again and a front door master with its own hooks works there. One that
    died with its machine is ended first, so the normal launch starts the next one at home. While the operator talks to
    the acting master, or once the home hive is silent again, the stand in acts on. A pass that was cut goes on from
    the record, and the notes a close owes are sent by the next one."""
    from scripts.hive import registry
    from scripts.swarm import master_move, operator_grace

    record = current(store.redis, slug)
    if not record.state:
        return _tell(store, slug, record)
    front, live = None, set[str]()
    hive = registry.show(store.redis, record.home) if record.reason == "empty seat" else None
    home_ready = hive is not None and registry.live(hive, now_ms)
    if home_ready or _home_beats(store, slug, record, now_ms):
        front, live = _front_at_home(store, slug, record), runtime.live_names()
        if front and _died(store, front, live):
            silent_ms = now_ms - record.opened_at + config.master_move_grace * 1000
            return [master_move.start_again(slug, config, store, front, silent_ms, now_ms)]
    works = front is not None and _works(store, slug, front, live, now_ms)
    acting = [agent for agent in store.agents(slug) if agent.seat == record.seat]
    if not works or operator_grace.staying(store, slug, acting, live, now_ms):
        return _act_on(store.redis, slug, record, now_ms)
    if record.state == ACTING and not mark_returning(store.redis, slug, record.epoch):
        return []
    record = current(store.redis, slug)
    moved = return_mail(store, slug)
    if moved is None:
        return [f"{record.seat} acts until the progress email in flight has left"]
    owed = Owed(record.epoch + 1, record.seat, record.opened_at, now_ms, record.reason)
    store.redis.set(_owed_key(slug), json.dumps(owed._asdict()))
    if not close_record(store.redis, slug, record.epoch, now_ms):
        return []
    said = f"{seat_address(slug, MASTER)} has its duties back from {record.seat}, items returned: {len(moved)}"
    return [said, *_tell(store, slug, current(store.redis, slug))]


def _home_beats(store: RedisStore, slug: str, record: StandIn, now_ms: int, once: bool = False) -> bool:
    """Whether the home hive beats now and its front door beat came at least twice since the record opened, because one
    beat of a hive that goes silent again proves nothing. With ``once`` a single one will do."""
    from scripts.hive import registry

    hive, kept = registry.show(store.redis, record.home), store.redis.get(_home_key(slug))
    if hive is None or not registry.live(hive, now_ms) or not kept:
        return False
    beaten = HomeBeats(**json.loads(kept))
    return beaten.opened_at == record.opened_at and (once or beaten.last > beaten.first)


def _front_at_home(store: RedisStore, slug: str, record: StandIn) -> AgentRecord | None:
    from scripts.swarm import seat_fence

    for agent in store.agents(slug):
        leads = agent.lane == MASTER and agent.seat in ("", seat_address(slug, MASTER))
        here = leads and agent.state != "finished" and host(agent) == record.home
        if here and not seat_fence.replaced(store.redis, slug, agent.name):
            return agent
    return None


def front_is_back(store: RedisStore, slug: str, record: StandIn, runtime: Any, now_ms: int) -> bool:
    """Whether the front door works on its home hive again, from the first beat of that hive on; ``give_back`` returns
    the duties at the second."""
    front = _front_at_home(store, slug, record) if _home_beats(store, slug, record, now_ms, once=True) else None
    return front is not None and _works(store, slug, front, runtime.live_names(), now_ms)


def _died(store: RedisStore, front: AgentRecord, live: set[str]) -> bool:
    """Whether the session is gone: its hive reports without it, past the time its launch may take."""
    from scripts.hive import reports
    from scripts.swarm import master_start

    report = reports.judged(reports.Reports(store.redis).read(host(front)), front)
    launched = front.launched_at or front.started_at
    if front.name in live or report is None or report["observed_at"] < launched + master_start.deadline_ms(front):
        return False
    return reports.unlisted(report, front, launched)


def _works(store: RedisStore, slug: str, front: AgentRecord, live: set[str], now_ms: int) -> bool:
    """Whether the session is live and its own hooks reported since its launch. That sign is kept for one day, so for a
    session launched before that and left with none, its own hive says whether it runs."""
    from scripts.swarm import idle, master_start

    if front.name not in live:
        return False
    expired = now_ms - (front.launched_at or front.started_at) >= idle.BEAT_TTL_S * 1000
    return master_start.hooked(store, slug, front) or (expired and _runs_at_home(store, front))


def _runs_at_home(store: RedisStore, front: AgentRecord) -> bool:
    from scripts.hive import reports

    report = reports.judged(reports.Reports(store.redis).read(host(front)), front) or {}
    row: dict[str, Any] = report.get("executions", {}).get(front.execution_id, {})
    return row.get("generation") == front.generation and row.get("reported") is True


def _act_on(redis: Any, slug: str, record: StandIn, now_ms: int) -> list[str]:
    """Take back a return that can not end now, so the stand in keeps the duties and gets their mail again."""
    if record.state != RETURNING or not pass_on(redis, slug, record.epoch, Candidate(record.seat, record.hive), now_ms):
        return []
    return [f"the return of the duties stopped, {record.seat} acts on"]


def _tell(store: RedisStore, slug: str, record: StandIn) -> list[str]:
    """Bring back what was sent during the close and send the two notes it owes, each once. Another close owes none."""
    from scripts.inbox.outbox import stable_id
    from scripts.inbox.store import DuplicateItem, InboxStore

    kept = store.redis.get(_owed_key(slug))
    if not kept:
        return []
    owed, told = Owed(**json.loads(kept)), list[str]()
    if owed.epoch == record.epoch:
        return_mail(store, slug)
        front, inbox = seat_address(slug, MASTER), InboxStore(store.redis, keep_seat=True)
        ended = ENDED.format(front=front, at=_clock(owed.closed_at))
        for seat, text in ((owed.seat, ended), (front, _summary(store, slug, owed))):
            ref, item_id = f"{NOTE}{owed.epoch}", stable_id("give-back", slug, str(owed.epoch), seat)
            with suppress(DuplicateItem):
                inbox.send(TAKER, seat, text, ref=ref, fyi=True, item_id=item_id)
                told.append(f"told {seat} that the duties are back")
    store.redis.delete(_owed_key(slug))
    return told


def _summary(store: RedisStore, slug: str, owed: Owed) -> str:
    """What the front door needs to go on: who acted from when to when, the email, his answered lines, what is open."""
    from scripts.inbox.store import OPERATOR, InboxStore
    from scripts.swarm import progress_email
    from scripts.swarm_v2 import slave_seats

    mail = progress_email.read(store, Path(store.config(slug).repo).name, Path.home())
    sent = int((progress_email.sent_at(mail) or 0) * 1000) if mail else 0
    email = f"the last progress email went out at {_clock(sent)}" if sent >= owed.opened_at else NO_EMAIL
    away = (owed.seat, slave_seats.slave_seat_address(slug, owed.seat))
    answered = still_open = 0
    for inbox in InboxStore(store.redis).worlds():
        closed = [item for seat in away for item in inbox.inbox(seat) if item.state == "done"]
        answered += sum(item.sender == OPERATOR and item.updated_at >= owed.opened_at for item in closed)
        still_open += sum(len(inbox.open_items(seat_address(slug, lane))) for lane in (MASTER, SLAVE))
    return SUMMARY.format(
        seat=owed.seat,
        opened=_clock(owed.opened_at),
        closed=_clock(owed.closed_at),
        reason=owed.reason,
        email=email,
        answered="1 line" if answered == 1 else f"{answered} lines",
        still_open="1 item is" if still_open == 1 else f"{still_open} items are",
    )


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


def candidate(store: RedisStore, config: SwarmConfig, now_ms: int, left: str = "") -> Candidate | None:
    """The lowest numbered live master seat but ``left`` on another beating hive than home. None when no home is known,
    and when that seat is the front door's own, which then works elsewhere and needs nobody to stand in."""
    slug, away = config.slug, home(store, config)
    if not away:
        return None
    agents = store.agents(slug)
    named = {agent.name: agent for agent in agents}
    held = masters.held(store.redis, slug, agents)  # pyright: ignore[reportUnknownMemberType]
    for seat, name in held.items():
        agent = named.get(name)
        if agent and is_seat(seat) and seat != left and host(agent) != away and runs(store, agent, now_ms):
            return None if seat == seat_address(slug, MASTER) else Candidate(seat, host(agent))
    return None


def runs(store: RedisStore, agent: AgentRecord, now_ms: int) -> bool:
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


def _clock(at_ms: int) -> str:
    return datetime.fromtimestamp(at_ms / 1000, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def line(redis: Any, slug: str) -> str:
    return _line(slug, current(redis, slug))


def _line(slug: str, record: StandIn) -> str:
    said = f"acting seat  {_seat(slug, record)}  epoch {record.epoch}"
    if not record.since:
        return f"{said}  no stand in was ever open"
    said = f"{said}  since {_clock(record.since)}"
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
