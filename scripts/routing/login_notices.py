"""What the stored claude ai logins tell by themselves: the end of a renewal only a person can finish, the last login
with room that runs out, and the count line of the progress mail.

Every machine keeps what it knows of its logins in one record of the swarm store, and each reader puts the records of
all machines together, since no machine holds every login. The seats hear of both by inbox; the operator gets a mail
only once no login answers any more. A notice is claimed there before it is sent, so one login and episode gives one
inbox item for a seat and at most one mail, whatever machine or process sees it first; a failed send gives the claim
back to the next check.
"""

import hashlib
import json
import os
import re
import sys
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import TypedDict, cast

from scripts import master_claude_login as login
from scripts import master_login_history, master_logins, openbao_kv, operator_env
from scripts import master_login_renewal as renewal
from scripts.events.bus import StateConflict
from scripts.events.redis_state import AtomicStateStore
from scripts.inbox.store import DuplicateItem, InboxError, InboxStore
from scripts.routing import login_expiry, reservation
from scripts.swarm import store as swarm_store
from scripts.swarm.store import RedisStore

BUCKET = "login-notices"
MACHINE, EPISODE = "machine.", "critical-episode"
WINDOW_S, SPAN_H = 6 * 3600, 3.0
STALE_S = 3 * 3600
CRITICAL_H = 24.0
ROOT = Path(__file__).resolve().parents[2]
LOGINS = re.compile(r"\blogins?\b", re.IGNORECASE)
COMMAND = "agentihooks claude login --master --renew --slot {slot}"
STOPPED = (
    "The renewal of master login slot {slot} ({account}) ended at a page only a person passes, a captcha or a sign in, "
    "so no renewal finishes by itself. The login {ends}. Other logins with room: {others}. This command on a terminal "
    "of {machine} signs it in: {command}"
)
CRITICAL = (
    "Critical: master login slot {slot} ({account}), the one in use, has {room} and no other login has room. No master "
    "starts on a pool token; the front door goes on by itself with the first login that has room."
)
HOURS = "about {hours:.0f} hours of room at the rate of the last six hours"
SPENT = "no room left"
SIGNS_IN = " Slot {slot} ({account}) is signed in with: {command}"
SUBJECT = "No master claude.ai login that answers is left"
MAIL = (
    "Master login slot {slot} ({account}) {broke}\n\nIts renewal ended at a page only a person passes, a captcha or a "
    "sign in, and no other master login answers. This command on a terminal of {machine} signs it in: {command}"
)
REFUSED = "was refused. It was last signed in {signed}, and that sign in had not run out: it ends {ends}."
UNDATED = "was refused. It was last signed in {signed}, and its end was never stored."
RAN_OUT = "ran out on {ends}. It was last signed in {signed}."
UNREPORTED = "Master logins: no machine reported them in the last three hours."
COUNTS = (
    "Master logins: {good} good, {renewed} signed in again by themselves since the last mail, {stopped} stopped at a "
    "page only a person passes."
)
ENDED = " {ended} ended or refused, renewed by the clock."


class Row(TypedDict):
    """One stored login as a machine sees it. ``judged`` is the last try that ended at a page for a person, ``alone``
    the last sign in without one, ``room`` the percent of the week above the line at which a master leaves."""

    slot: int
    account: str
    ends: int | None
    stopped: bool
    refused: bool
    judged: float
    alone: float
    used: bool
    room: float
    hours: float | None
    seen: float
    machine: str


class Record(TypedDict):
    at: float
    rows: list[Row]
    readings: dict[str, list[list[float]]]


class Episode(TypedDict):
    id: float
    account: str
    room: float


@dataclass(frozen=True)
class Notice:
    key: str
    text: str


def _digest(*parts: object) -> str:
    return hashlib.sha256(repr(parts).encode()).hexdigest()


def _readings(kept: Sequence[list[float]], account: str, now: float) -> list[list[float]]:
    """The week readings of the last six hours, begun anew once the week was reset."""
    _, used, seen = master_logins.usage(account, now)
    found = [reading for reading in kept if seen - reading[0] <= WINDOW_S]
    if found and found[-1][1] > used:
        found = []
    return found if not seen or (found and found[-1][0] >= seen) else [*found, [seen, used]]


def _hours(room: float, readings: Sequence[list[float]]) -> float | None:
    """How long ``room`` lasts at the rate of the readings; None when they say too little."""
    if room <= 0:
        return 0.0
    if not readings:
        return None
    span, burned = (readings[-1][0] - readings[0][0]) / 3600, readings[-1][1] - readings[0][1]
    return room * span / burned if span >= SPAN_H and burned > 0 else None


def _room(account: str, now: float) -> float:
    if login.drained(account, now):
        return 0.0
    return master_logins.left(account, now) - (100.0 - reservation.master_leaves())


def _row(number: int, account: str, earlier: Row | None, readings: Sequence[list[float]], now: float) -> Row:
    last, ends, current = renewal.last_try(number), login.refresh_expires(number), login.kept()
    before = earlier if earlier and earlier["account"] == account else None
    judged, alone = (before["judged"], before["alone"]) if before else (0.0, 0.0)
    fresh = last is not None and renewal.needs_person(number) and last["at"] > judged
    if last and fresh:
        judged = last["at"]
    if last and last["result"] == renewal.SIGNED_IN and not last.get("hand"):
        alone = last["at"]
    room = _room(account, now)
    return Row(
        slot=number,
        account=account,
        ends=ends,
        stopped=fresh or (before is not None and before["stopped"] and before["ends"] == ends),
        refused=login.refused(number),
        judged=judged,
        alone=alone,
        used=(current.get("slot"), current.get("account")) == (number, account),
        room=room,
        hours=_hours(room, readings),
        seen=readings[-1][0] if readings else 0.0,
        machine=login.machine(),
    )


def _save(states: AtomicStateStore, now: float) -> None:
    """Keep what this machine knows of its logins now. Of two processes that write at once, one is refused and leaves
    its telling to the next check."""
    key = MACHINE + login.machine()
    entry, named = states.get(key), login.logins()
    kept = cast(Record, json.loads(entry.value)) if entry else Record(at=0.0, rows=[], readings={})
    before = {row["slot"]: row for row in kept["rows"]}
    readings = {account: _readings(kept["readings"].get(account, []), account, now) for account in named.values()}
    rows = [_row(number, account, before.get(number), readings[account], now) for number, account in named.items()]
    value = json.dumps(Record(at=now, rows=rows, readings=readings)).encode()
    if entry is None:
        states.create(key, value)
    else:
        states.update(key, value, entry.revision)


def _together(rows: Sequence[Row]) -> Row:
    """One slot out of what each machine says of it: only the machines that hold its newest sign in count."""
    newest = max(row["ends"] or 0 for row in rows)
    same = [row for row in rows if (row["ends"] or 0) == newest]
    latest = max(same, key=lambda row: row["seen"])
    source = next((row for row in same if row["stopped"]), latest)
    return Row(
        slot=latest["slot"],
        account=latest["account"],
        ends=latest["ends"],
        stopped=source["stopped"],
        refused=all(row["refused"] for row in same),
        judged=source["judged"],
        alone=max(row["alone"] for row in rows),
        used=any(row["used"] for row in same),
        room=latest["room"],
        hours=latest["hours"],
        seen=latest["seen"],
        machine=source["machine"],
    )


def _records(states: AtomicStateStore) -> list[Record]:
    return [cast(Record, json.loads(entry.value)) for entry in states.matching(f"{MACHINE}*")]


def _rows(states: AtomicStateStore, now: float) -> list[Row]:
    found: dict[int, list[Row]] = {}
    for row in (row for record in _records(states) if now - record["at"] <= STALE_S for row in record["rows"]):
        found.setdefault(row["slot"], []).append(row)
    return [_together(found[slot]) for slot in sorted(found)]


def _works(row: Row, now: float) -> bool:
    return not row["refused"] and (row["ends"] is None or row["ends"] > now * 1000)


def _roomy(rows: Iterable[Row], slot: int, now: float) -> list[Row]:
    """The logins other than ``slot`` a master can start on."""
    return [row for row in rows if row["slot"] != slot and row["room"] > 0 and _works(row, now)]


def _command(row: Row) -> str:
    return COMMAND.format(slot=row["slot"])


def _signs_in(row: Row) -> str:
    return SIGNS_IN.format(slot=row["slot"], account=row["account"], command=_command(row))


def _stop(row: Row, rows: Sequence[Row], now: float) -> Notice:
    state = "ends" if _works(row, now) else "no longer works, its date is"
    text = STOPPED.format(
        slot=row["slot"],
        account=row["account"],
        ends=f"{state} {login_expiry.date(row['ends'])}",
        others=len(_roomy(rows, row["slot"], now)),
        machine=row["machine"],
        command=_command(row),
    )
    return Notice(_digest("stopped", row["account"], row["ends"]), text)


def _critical(states: AtomicStateStore, rows: Sequence[Row], now: float) -> Notice | None:
    """The notice of the login in use while it has under a day of room and no other one has any. The episode ends once
    another login has room, another login is in use or the week of this one was reset."""
    used = next((row for row in rows if row["used"]), None)
    if used is None:
        return None
    others = bool(_roomy(rows, used["slot"], now))
    entry = states.get(EPISODE)
    held = cast(Episode, json.loads(entry.value)) if entry else None
    if entry and held and (others or held["account"] != used["account"] or used["room"] > held["room"] + 1):
        states.delete(EPISODE, entry.revision)
        held = None
    hours = used["hours"] if _works(used, now) else 0.0
    if held is None:
        if others or hours is None or hours >= CRITICAL_H:
            return None
        held = Episode(id=now, account=used["account"], room=used["room"])
        states.create(EPISODE, json.dumps(held).encode())
    room = HOURS.format(hours=hours) if hours else SPENT
    text = CRITICAL.format(slot=used["slot"], account=used["account"], room=room)
    helps = "".join(_signs_in(row) for row in rows if row["stopped"] and row["room"] > 0)
    return Notice(_digest("critical", held["id"], held["account"]), text + helps)


def _once(states: AtomicStateStore, key: str, send: Callable[[], bool]) -> None:
    """Send what no process has claimed under ``key``; a send that failed or broke off gives the claim back."""
    try:
        revision = states.create(key, b"{}")
    except StateConflict:
        return
    sent = False
    try:
        sent = send()
    finally:
        if not sent:
            states.delete(key, revision)


def _signed(row: Row, environ: Mapping[str, str]) -> str:
    """When the login of ``row`` was signed in, by the history of its slot here and in the shared record."""
    kept = master_login_history.rows(login.root(row["slot"]), row["slot"], openbao_kv.from_env(environ))
    of_login = (item for item in kept if (item["account"], item["sign_in_ends"]) == (row["account"], row["ends"] or 0))
    at = max((item["at"] for item in of_login if item["event"] == "login"), default=None)
    return "at an unknown time" if at is None else f"on {login_expiry.date(int(at * 1000))}"


def _broke(row: Row, environ: Mapping[str, str], now: float) -> str:
    said = UNDATED if row["ends"] is None else REFUSED if row["ends"] > now * 1000 else RAN_OUT
    return said.format(signed=_signed(row, environ), ends=login_expiry.date(row["ends"]))


def _mail(row: Row, now: float) -> bool:
    from scripts.swarm import operator_email

    environ = dict(os.environ)
    operator_env.fill(environ)
    text = MAIL.format(
        slot=row["slot"],
        account=row["account"],
        broke=_broke(row, environ, now),
        machine=row["machine"],
        command=_command(row),
    )
    refused = operator_email.send(SUBJECT, text, environ, str(ROOT))  # pyright: ignore[reportUnknownMemberType]
    if refused:
        print(f"[agenti] operator login email refused: {refused}", file=sys.stderr)
    return not refused


def _experts(store: RedisStore, slug: str) -> list[str]:
    """The seats of the running experts whose mission is the logins."""
    from scripts.swarm import expert_lineage

    return [found.seat for found in expert_lineage.running(store, slug) if LOGINS.search(found.title)]


def _inbox(store: RedisStore, slug: str) -> InboxStore:
    """The inbox that keeps an item at the front door seat while a master works there, and hands it to the next live
    master while that seat is empty."""
    from scripts.swarm_v2 import front_door, masters

    live = masters.held(store.redis, slug, masters.seat_holders(store, slug))  # pyright: ignore[reportUnknownMemberType]
    return InboxStore(store.redis, keep_seat=front_door.seat(slug) in live)


def _leave(inbox: InboxStore, seat: str, digest: str, text: str) -> bool:
    from scripts.storage.errors import StoreError
    from scripts.swarm_v2.masters_channel import SWARM

    ref, item = f"inbox-escalation:login-notice:{digest}", f"login-notice-{digest}"
    try:
        inbox.send(SWARM, seat, text, ref=ref, item_id=item)  # pyright: ignore[reportUnknownMemberType]
    except DuplicateItem:
        return True
    except (OSError, StoreError, InboxError) as exc:
        print(f"[agenti] master login notice not delivered to {seat}: {exc}", file=sys.stderr)
        return False
    return True


def _tell(states: AtomicStateStore, store: RedisStore, slugs: Sequence[str], notice: Notice) -> None:
    from scripts.swarm_v2 import front_door

    for slug in slugs:
        inbox = _inbox(store, slug)
        for seat in (front_door.seat(slug), *_experts(store, slug)):
            digest = _digest(notice.key, seat)
            _once(states, digest, partial(_leave, inbox, seat, digest, notice.text))


def _any_answers(states: AtomicStateStore, rows: Sequence[Row], now: float) -> bool:
    """Whether a login still answers. A slot no machine reported lately counts by its last report, since a machine
    that is off ends no login."""
    seen = {row["slot"] for row in rows}
    silent = [row for record in _records(states) for row in record["rows"] if row["slot"] not in seen]
    return any(_works(row, now) for row in (*rows, *silent))


def _mail_none_left(states: AtomicStateStore, rows: Sequence[Row], now: float) -> None:
    """Mail the operator once no login answers any more, for one stopped login, the first with room. Nothing is
    claimed while a login still answers, so the mail can go out later."""
    stopped = [row for row in rows if row["stopped"]]
    if stopped and not _any_answers(states, rows, now):
        named = next((row for row in stopped if row["room"] > 0), stopped[0])
        _once(states, _digest("none left", named["account"], named["ends"]), partial(_mail, named, now))


def check() -> None:
    """Save what this machine knows of its logins, then tell the seats once of each one only a person signs in again
    and of a last login that runs out, and mail the operator once none answers. A hive member may not write the record
    and leaves all of it to the machines that may."""
    from scripts.hive import scope
    from scripts.routing import login_schedule
    from scripts.swarm import fencing

    if scope.member():
        return
    try:
        slugs = login_schedule.running()
        if not slugs or not login.logins():
            return
        store: RedisStore = swarm_store.connect()  # pyright: ignore[reportUnknownMemberType]
        states, now = AtomicStateStore(store.redis, BUCKET), time.time()
        _save(states, now)
        rows = _rows(states, now)
        for row in (row for row in rows if row["stopped"]):
            _tell(states, store, slugs, _stop(row, rows, now))
        if critical := _critical(states, rows, now):
            _tell(states, store, slugs, critical)
        _mail_none_left(states, rows, now)
    except (OSError, StateConflict, swarm_store.Unreachable, *fencing.unavailable()) as exc:
        print(f"[agenti] master login notices not checked: {exc}", file=sys.stderr)


def line(store: RedisStore, since: float | None, now: float) -> str:
    """The one line of the progress mail on the logins: how many are good, were signed in again by themselves after
    ``since`` and are stopped, with the command for each stopped one. It never stays out, so a gap shows."""
    rows = _rows(AtomicStateStore(store.redis, BUCKET), now)
    if not rows:
        return UNREPORTED
    stopped = [row for row in rows if row["stopped"]]
    ended = sum(not row["stopped"] and not _works(row, now) for row in rows)
    said = COUNTS.format(
        good=len(rows) - len(stopped) - ended,
        renewed=sum(row["alone"] > (since or 0.0) for row in rows),
        stopped=len(stopped),
    )
    return said + (ENDED.format(ended=ended) if ended else "") + "".join(map(_signs_in, stopped))
