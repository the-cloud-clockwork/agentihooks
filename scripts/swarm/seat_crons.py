"""The standing master seat crons: one code owned list the agentihooks scheduler keeps aimed at the front door's slave
seat, but for the safety nudge kept at the front door seat, ensured when a swarm starts or its front door master joins
and cancelled when the swarm stops or closes."""

import shutil
import sys
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any, Protocol, cast

from scripts.inbox.seats import SeatRegistry, is_seat
from scripts.scheduler import commands
from scripts.scheduler.core import BUCKET, Scheduler
from scripts.scheduler.lease import LEASE_SECONDS, Busy, Lease, LostLock, dispatch_lock, held
from scripts.scheduler.slots import InboxSlot, swarm_store
from scripts.swarm import duty_state, naming, progress_email, safety_nudge
from scripts.swarm.store import MASTER, RedisStore, SwarmConfig, SwarmError
from scripts.swarm_v2 import front_door, slave_seats, stand_in

OWNER = "agentihooks master seat crons"
SAFETY_OWNER = "agentihooks master safety nudge"
CODE_OWNERS = (OWNER, SAFETY_OWNER)
LOCK = "seat-crons-lock"
WAIT_S = 30
AGAIN_S = 10
ENDED = ("stopping", "stopped")
QUIET = "Write nothing to the operator."
EMAIL_CHECK = progress_email.EMAIL_CHECK
EMAIL_READ: dict[str, float] = {}
OVERDUE_S = 1800
OVERDUE = (
    "The progress email to the operator is overdue: the due check of {at:%Y-%m-%d %H:%M} UTC should have sent it and "
    "none went out since. Find out what kept the slave from sending it, then have it sent now. Its state "
    "shows with agentihooks progress-email read {repo}."
)
ASK_S = 900
ASK = (
    "The progress email to the operator goes out at {at:%H:%M} UTC and its sender has no Google sign in. Save a copy of "
    "his doc for it now: in a checkout of {repo} run the swarm-progress-notification-email skill's collect.py with "
    "--save. Without it the email goes out from the last copy and names that copy's hour. " + QUIET
)
DOCUMENT = "seat-crons"
TICKED = "tick"
SERVED = "seat_docs"
MOVING = "moving"
ARRIVED = "arrived"
STAMP_S = 60
BACKUP_S = 600


@dataclass(frozen=True)
class Place:
    """Where one swarm's seat crons point: its slug, the payload files its duty crons need on this host, and whether
    the swarm store holds resource readings, which then need no file."""

    slug: str
    email: Path
    resources: Path
    enabled: object = None
    readings: bool = False


@dataclass(frozen=True)
class SeatCron:
    """One standing master seat cron: the duty's name, its schedule, the prompt it delivers, what this host lacks to run
    it (None when the swarm wants none), the executables it declares and whether it stays at the master's own seat."""

    name: str
    expression: str
    prompt: str
    lacks: Callable[[Place], list[str] | None]
    tools: tuple[str, ...] = ()
    master: bool = False


def _always(place: Place) -> list[str]:
    return []


def _file(path: Path) -> list[str]:
    return [] if path.is_file() else [str(path)]


def _resources(place: Place) -> list[str]:
    return [] if place.readings else _file(place.resources)


def _email(place: Place) -> list[str] | None:
    if place.enabled is False:
        return None
    return [] if place.enabled is True else [f"an enabled progress email of {place.email.parent.name}"]


def missed_check(record: progress_email.Record | None, now: float) -> float | None:
    """When the due check ran that should have sent the progress email, once OVERDUE_S passed after it with none sent;
    None while the email is on time, off or not set up."""
    check = None if record is None else progress_email.check_at(record)
    return check if check is not None and now - check >= OVERDUE_S else None


def copy_check(record: progress_email.Record | None, now: float) -> float | None:
    """When the due check runs that sends the next progress email, from ASK_S before it; None at any other time."""
    check = None if record is None else progress_email.check_at(record)
    return check if check is not None and 0 < check - now <= ASK_S else None


def _alarm(store: RedisStore, slug: str, now: float) -> None:
    """Give the front door master one item per progress email that is overdue, and one that asks for a copy of the doc
    before each is sent; the ref keeps both from the live slave, which did not send the one and has no Google sign in
    for the other."""
    from scripts.inbox.outbox import stable_id
    from scripts.inbox.store import DuplicateItem, InboxError, InboxStore

    if now - EMAIL_READ.get(slug, 0) < STAMP_S:
        return
    EMAIL_READ[slug] = now
    try:
        config = store.config(slug)
        if config.state in ENDED:
            return
        repo = Path(config.repo).name
        record = progress_email.read(store, repo, Path.home())
        kind, words, check = "progress-email", OVERDUE, missed_check(record, now)
        if check is None:
            kind, words, check = "progress-email-doc", ASK, copy_check(record, now)
        if check is None:
            return
        key = f"{kind}:{slug}:{check:.0f}"
        text = words.format(at=datetime.fromtimestamp(check, UTC), repo=repo)
        inbox = InboxStore(store.redis)
        inbox.send("swarm", front_door.seat(slug), text, ref=f"inbox-escalation:{key}", item_id=stable_id(key))
    except DuplicateItem:
        return
    except (SwarmError, InboxError) as exc:
        print(f"warning: the progress email of {slug} was not checked: {exc}", file=sys.stderr)


RETIRED = ("7,37 * * * *", "11,41 * * * *", "3,23,53 * * * *", "5,35 * * * *")
SLAVE_REPORT = "9,39 * * * *"
CRONS = (
    SeatCron(
        "progress-email",
        EMAIL_CHECK,
        'Progress email due check (seat cron): run `bash "${{CLAUDE_CONFIG_DIR:-$HOME/.claude}}/skills/'
        'swarm-progress-notification-email/scripts/due_check.sh" {repo}`. On no stop. On yes follow the '
        "swarm-progress-notification-email skill steps from lock acquire through mark sent. " + QUIET,
        _email,
        ("jq",),
    ),
    SeatCron(
        "safety-nudge",
        "17 * * * *",
        safety_nudge.TEXT + ", read agentihooks swarm {slug} status for the last tick pass, the controller, spawns "
        "held, host room and the front door seat, and act on whatever it finds stalled, crashed or stale. " + QUIET,
        _always,
        master=True,
    ),
    SeatCron(
        "resource-check",
        "27,57 * * * *",
        "Resource check (seat cron): find CPU and memory leaks, overuse and misuse by agentihooks and the swarm, and "
        "get them fixed. Where this computer lacks the command agentihooks duty-state, claim nothing and keep the "
        "readings in ~/.agentihooks/swarm/{slug}/master/resource-check.log. First agentihooks duty-state claim {slug} 'resource check', and again before each step to keep "
        "it; unless it says claimed, stop. 1) This host: top sampled over a few seconds, docker stats where docker runs, and processes "
        "by RSS and CPU; flag any agentihooks, ledger, hive, controller, scheduler, serena, claude, codex or test "
        "process above one core for ten minutes, any RSS that grew since the last check, orphans with no live owner, "
        "and parallel bursts that saturate the cores. 2) Cluster: kubectl top pods in agentihooks-swarm and the hive "
        "namespaces against their requests and limits, restarts and OOM kills. 3) Compare with the last reading "
        "of this computer in agentihooks duty-state read {slug} readings, the newest at its end, and add the new one "
        "with agentihooks duty-state append {slug} readings, its text on standard input. 4) For every offender: a "
        "scouter proves the cause from live data and the code, then file or rank the fix task, or close it as expected "
        "load with the evidence. Never kill a shared ledger server or a live agent's process to cut load. Last "
        "agentihooks duty-state release {slug} 'resource check'. " + QUIET,
        _resources,
        ("top", "kubectl"),
    ),
    SeatCron(
        "completion-check",
        "19,49 * * * *",
        "Task completion check (seat cron), your main duty, paused swarm or not. One whole round now, in this order. Its "
        "list, report and log are in the swarm store, alike on every computer; text to save goes in on standard input. "
        "Where this computer lacks the command agentihooks duty-state, use list.md, report.md, log.md and claims/ in "
        "~/.agentihooks/swarm/{slug}/completion/ instead, made when missing. First agentihooks duty-state claim {slug} "
        "'completion round', and again before each step to keep it; unless it says claimed, stop. Never judge a task yourself and never take a master's word. "
        "In commands use a task's number and short title with only letters, digits, spaces and dashes. 1) LIST. "
        "agentihooks duty-state read {slug} list names what is worked on, one address per line; the master and you add "
        "lines with agentihooks duty-state append {slug} list and take them out with agentihooks duty-state remove "
        "{slug} list, you only what the master or the operator named. No line, or every task proven: write no task "
        "pending into the log, drop the holds of step 4 and go to the end; a list that could not be read is not an empty "
        "one. Take every task under each address, struck or not, but not those the report calls proven. Of a ledger take "
        "the open ones and those called done since the last report, on the first round those of the last day. 2) CHECK. "
        "Claim each task with agentihooks duty-state claim {slug} 'TASK', free again after 30 minutes; skip one refused. "
        "Start up to 5 task-completion-reviewer sub agents side by side, each with its "
        "addresses and at most 20 tasks by name; with more tasks take those checked longest ago first. 3) SAVE. Compare "
        "with agentihooks duty-state read {slug} report, then save it whole with agentihooks duty-state write {slug} "
        "report, one line per task with its state, time checked, last step of 4 taken and "
        "held id. Keep the lines of proven tasks, of tasks not checked now and of a list that could not be read. End "
        "your claims with agentihooks duty-state release {slug} 'TASK'. 4) POKE. Only for a task checked in this round "
        "that is not proven and has nobody on it or has not "
        "moved: take the next step, one a round; a task that moved starts again at the first. A task has moved when its "
        "state or what is missing changed, or when a session, branch or pull request for it changed in the last hour. A "
        "task not checked, and one that is done and only waits for a rare event, gets the first step once and no other. "
        "A ledger task that only waits its turn is counted, not poked. First step: one message for all of them, "
        "agentihooks msg send {master} 'POKE 1', a line per task: its state, what is missing, who works on it, since "
        "when? Second: agentihooks seat limits hold 'Completion check: TASK' --slug {slug}, and keep the id it prints; "
        "where that command is missing send POKE 2, BLOCKED WORK instead. Third: one mail a day to the operator with all "
        "ignored tasks in it, short and plain, each with its state and how long it is ignored, only with "
        "the notifications-send_email tool and only to the address already set up for this operator. If the tool or the "
        "address is missing, write that into the log and send nothing, by no other way. Note the mail there. Drop a "
        "hold, agentihooks seat limits drop ID 'REASON' --slug {slug}, only by an id you kept, once its task is proven or no longer on the list; every other limit is the operator's. 5) LOG. "
        "One line with agentihooks duty-state append {slug} log: counts, pokes, mails; agentihooks duty-state read {slug} "
        "log shows the earlier ones. If {master} is your own seat, act on the tasks instead of poking. However the round "
        "ends, last agentihooks duty-state release {slug} 'completion round'. Apart from that mail: " + QUIET,
        _always,
    ),
)


def place(config: SwarmConfig, home: Path) -> Place:
    """The payload files a swarm's duty crons need on this host: the resource readings in the master duty folder of the
    swarm under the agentihooks home, and the progress email skill's own state folder under the home and the swarm repo
    name."""
    duties = home / ".agentihooks" / "swarm" / config.slug / "master"
    return Place(
        config.slug,
        home / progress_email.FOLDER / Path(config.repo).name / "state.json",
        duties / "resource-check.log",
    )


def document(store: RedisStore, slug: str) -> Scheduler:
    """The one scheduler document holding the swarm's seat crons, on the swarm store, whichever host opens it."""
    from scripts.events.redis_state import AtomicStateStore

    state = AtomicStateStore(store.redis, BUCKET)
    return Scheduler(state, namespace=store.key(slug, DOCUMENT), seat=front_door.seat(slug))


def documents(store: RedisStore) -> list[Scheduler]:
    """The seat cron document of every swarm the store indexes that holds one."""
    from scripts.events.redis_state import AtomicStateStore

    slugs = store.slugs()
    names = [document(store, slug).name("entries") for slug in slugs]
    found = AtomicStateStore(store.redis, BUCKET).get_many(names)
    return [document(store, slug) for slug, stored in zip(slugs, found) if stored is not None]


Document = dict[str, Any]


class Documented(Protocol):
    """The scheduler calls this module makes, each document typed as the state store holds it."""

    def document(self) -> Document: ...

    def change(self, change: Callable[[Document], None], *, lease: Lease | None = None) -> None: ...

    def update(self, entry_id: str, change: Callable[[Document], None], *, lease: Lease | None = None) -> None: ...


def _typed(on: Scheduler) -> Documented:
    return cast("Documented", on)


def _served(slug: str, kept: Document) -> None:
    kept.setdefault(SERVED, {})[slug] = True


def scheduler(slug: str) -> Scheduler:
    """The swarm's seat cron document, its slug named in this host's scheduler document so this host's runner fires
    it while no tick does."""
    host = commands.connect()
    _typed(host).change(partial(_served, slug))
    return document(swarm_store(host.state), slug)


def _ticked(on: Scheduler) -> float:
    return float(on.read(TICKED) or 0)


def _due(on: Scheduler, now: float) -> bool:
    return Scheduler._has_work(_typed(on).document(), now)  # pyright: ignore[reportPrivateUsage]


def fire(store: RedisStore, slug: str, now: float) -> list[str]:
    """Stamp the swarm's seat cron document as served by the tick, then deliver its due seat crons under its dispatch
    lease; a host runner holding that lease leaves them to the runner."""
    on = document(store, slug)
    if now - _ticked(on) >= STAMP_S:
        on.put(TICKED, str(now))
    if not _due(on, now):
        return []
    try:
        fired = on.run_due(now=now)
    except (Busy, LostLock):
        return []
    return [f"fired {fired} seat crons of {slug}"] if fired else []


def _seat_slug(row: dict[str, Any]) -> str:
    """The swarm whose seat inboxes are every target of an active, pending or moving cron or timer, else nothing."""
    if row["kind"] not in ("cron", "timer") or row["state"] not in ("active", "pending", MOVING) or not row["slots"]:
        return ""
    if any(slot["kind"] != "inbox" or not is_seat(slot["address"]) for slot in row["slots"]):
        return ""
    slugs = {slot["address"].rpartition("@")[2] for slot in row["slots"]}
    return slugs.pop() if len(slugs) == 1 else ""


def _targets(row: Document) -> list[Document]:
    return [{key: value for key, value in slot.items() if key not in ("id", "signal")} for slot in row["slots"]]


def _same(one: Document, other: Document) -> bool:
    fields = ("expression", "timezone", "owner", "payload")
    return _targets(one) == _targets(other) and all(one[field] == other[field] for field in fields)


def _takes_over(twin: Document, claimed: Document) -> bool:
    """Whether the twin takes a moved cron's claimed slot: it has not fired that slot, or claimed it too and reached
    fewer targets."""
    if twin["state"] == "active":
        return twin["due"] <= claimed["scheduled_at"]
    own: Document = twin.get("pending", {})
    return own.get("scheduled_at") == claimed["scheduled_at"] and len(own["delivered"]) < len(claimed["delivered"])


def _insert(row: Document, kept: Document) -> None:
    """Take a moved row in once. A timer never folds into its twin, and its arrival mark keeps a cut move from
    putting it back after it fired and was reaped."""
    entries = kept["entries"]
    if row["id"] in entries or row["id"] in kept.get(ARRIVED, {}):
        return
    if row["kind"] == "timer":
        entries[row["id"]] = row
        kept.setdefault(ARRIVED, {})[row["id"]] = True
        return
    twin = next((one for one in entries.values() if one["state"] in commands.OPEN and _same(one, row)), None)
    if twin is None:
        entries[row["id"]] = row
    elif row["state"] == "pending":
        if _takes_over(twin, row["pending"]):
            twin.update(state="pending", pending=row["pending"])
    elif twin["state"] == "active":
        twin["due"] = min(twin["due"], row["due"])


def _mark(current: Document) -> None:
    if current["state"] in ("active", "pending"):
        current["state"] = MOVING


def _unmark(current: Document) -> None:
    current["state"] = "pending" if "pending" in current else "active"


def _dropped(entry_id: str, slug: str, kept: Document) -> None:
    kept["entries"].pop(entry_id, None)
    _served(slug, kept)


def _landed(entry_id: str, kept: Document) -> None:
    kept.get(ARRIVED, {}).pop(entry_id, None)


def _move(host: Scheduler, on: Scheduler, slug: str, entry_id: str, lease: Lease) -> None:
    """Move one cron or timer from the host document into the swarm document: marked moving so the host never claims it
    again, written into the swarm document by id or, a cron, folded into its twin there, then dropped from the host
    document. A pending row moves with its pending details, so its receipt ids stay unless its twin keeps its own. A
    swarm store that refuses the write puts it back to its state before the move on the host, but for a timer an
    earlier pass marked: that pass may have copied it, so it waits for the store."""
    from scripts.storage.errors import LoginRefused, NotPermitted

    hosted = _typed(host)
    resumed = hosted.document()["entries"][entry_id]["state"] == MOVING
    hosted.update(entry_id, _mark, lease=lease)
    record: Document = hosted.document()["entries"][entry_id]
    if record["state"] != MOVING:
        return
    row: Document = {**record}
    _unmark(row)
    try:
        _typed(on).change(partial(_insert, row))
    except (LoginRefused, NotPermitted):
        if row["kind"] == "cron" or not resumed:
            hosted.update(entry_id, _unmark, lease=lease)
        raise
    hosted.change(partial(_dropped, entry_id, slug), lease=lease)
    if row["kind"] == "timer":
        _typed(on).change(partial(_landed, entry_id))


def serve(host: Scheduler, now: float | None = None) -> None:
    """Move this host's seat crons and seat timers into their swarms' documents before the host claims them, then fire
    each swarm document this host wrote while no tick stamped it for BACKUP_S seconds, and report its overdue progress
    email. An ended swarm first loses the crons its stop left, and nothing of it fires while another holds the setup
    lock. A row with any target other than a seat inbox of one known swarm stays on the host."""
    now = time.time() if now is None else now
    hosted = _typed(host).document()
    rows: list[Document] = list(hosted["entries"].values())
    found: list[tuple[str, str]] = [(slug, str(row["id"])) for row in rows if (slug := _seat_slug(row))]
    served: dict[str, bool] = hosted.get(SERVED) or {}
    if not found and not served:
        return
    store = swarm_store(host.state)
    known: set[str] = set(store.slugs()) if found else set()
    moving = [(slug, entry_id) for slug, entry_id in found if slug in known]
    if moving:
        with dispatch_lock(host.state, host.name("entries"), host.holder) as lease:
            for slug, entry_id in moving:
                _move(host, document(store, slug), slug, entry_id, lease)
        served = _typed(host).document().get(SERVED) or {}
    for slug in served:
        _alarm(store, slug, now)
        on = document(store, slug)
        if _ended(store, slug) and not _swept(store, on, slug):
            continue
        if now - _ticked(on) >= BACKUP_S and _due(on, now):
            with suppress(Busy, LostLock):
                on.run_due(now=now)


def swarms() -> RedisStore:
    """The swarm store a ledger join reads the swarm and its master seats from."""
    from scripts.swarm import store

    return store.connect()  # pyright: ignore[reportUnknownMemberType]


def aimed(on: Scheduler, seat: str) -> list[dict[str, Any]]:
    """The open crons aimed at the seat's inbox, the soonest due first."""
    target = {"kind": "inbox", "address": seat}
    views: list[dict[str, Any]] = commands.entries(on, "cron")  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    return [view for view in views if target in view["targets"]]


def _drop(on: Scheduler, views: list[dict[str, Any]]) -> None:
    for view in views:
        commands.cancel(on, "cron", view["id"])  # pyright: ignore[reportUnknownMemberType]


def lacking(cron: SeatCron, where: Place) -> list[str] | None:
    """What this host lacks to run the cron, its payload files then its declared executables, or None when the swarm
    wants none."""
    lacked = cron.lacks(where)
    if lacked is None:
        return None
    return lacked + [tool for tool in cron.tools if shutil.which(tool) is None]


def _stood_in(on: Scheduler, slug: str) -> bool:
    return bool(stand_in.current(swarm_store(on.state).redis, slug).state)


def _text(cron: SeatCron, where: Place) -> str:
    return cron.prompt.format(
        slug=where.slug,
        repo=where.email.parent.name,
        master=front_door.seat(where.slug),
    )


def _take(older: Document, row: Document) -> None:
    """Cancel the row and keep what it held, in one write, so no tick fires its slot between the two."""
    older.clear()
    older.update(row)
    row["state"] = "cancelled"
    row.pop("pending", None)


def _carry(older: Document, row: Document) -> None:
    """Give a cron that replaces an older text of itself the slot the older row claimed, receipt id included, or the
    due time it already missed."""
    if "pending" in older:
        row.update(state="pending", pending=older["pending"])
    else:
        row["due"] = min(row["due"], older["due"])


def _settle(on: Scheduler, seat: str, cron: SeatCron, text: str, found: list[dict[str, Any]]) -> None:
    owner = SAFETY_OWNER if cron.master else OWNER
    own = [view for view in found if view["owner"] == owner]
    current = next((view for view in own if view["payload"] == text), None)
    stale = own[0] if own and current is None else None
    _drop(on, [view for view in found if view is not current and view is not stale])
    older: Document = {}
    if stale is not None:
        _typed(on).update(stale["id"], partial(_take, older))
    if current is None:
        made: Document = commands.add_cron(on, owner, InboxSlot(seat), text, expression=cron.expression)  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        if older:
            _typed(on).update(made["id"], partial(_carry, older))


def ensure(on: Scheduler, config: SwarmConfig, home: Path, wait_s: float | None = None) -> list[str]:
    """Keep each seat cron the swarm wants on the scheduler and return the ones kept without what they need. The
    safety nudge stays aimed at the front door seat, the master's one timer, and replaces one made by hand, so its
    deliveries always stay with the master; every other cron is aimed at the front
    door's slave seat, and its copy on the front door seat is cancelled once the slave seat holds it. A ready cron
    keeps, on its schedule, the first live cron the code owns whose text is still the code's; the rest, one a master
    made by hand included, are cancelled and a missing one is added; it takes the claimed or overdue slot of one the
    code owns with an older text. A cron this host lacks a payload file or
    executable for keeps every live cron on its schedule and adds none. A cron the swarm does not want, and every cron
    of a stopping or stopped swarm, is cancelled. A cron on a retired schedule on either seat, whoever made it, and the
    retired slave report cron the code aimed at the slave seat are cancelled. What this computer's
    files hold of the duty state is brought over to the swarm store where it holds none. While another master stands in
    for the front door no row changes: its inbox delivers them to the acting pair."""
    if _stood_in(on, config.slug):
        return []
    where = place(config, home)
    store = swarm_store(on.state)
    email = progress_email.read(store, where.email.parent.name, home)
    readings = duty_state.bring(store, config.slug, home)
    where = replace(where, enabled=email and email["state"].get("enabled"), readings=readings)
    front = front_door.seat(config.slug)
    side = slave_seats.slave_seat_address(config.slug, front)
    kept: list[str] = []
    with held(on.state, on.name(LOCK), WAIT_S if wait_s is None else wait_s, on.holder):
        live = {front: aimed(on, front), side: aimed(on, side)}
        _drop(on, [view for views in live.values() for view in views if view["expression"] in RETIRED])
        _drop(on, _reports(live[side]))
        for cron in CRONS:
            seat, other = (front, side) if cron.master else (side, front)
            found = [view for view in live[seat] if view["expression"] == cron.expression]
            moved = [view for view in live[other] if view["expression"] == cron.expression]
            lacked = None if config.state in ENDED else lacking(cron, where)
            if lacked is None:
                _drop(on, found + moved)
            elif lacked:
                if found or moved:
                    kept.append(f"{cron.expression} cron without {', '.join(lacked)}")
            else:
                _drop(on, moved)
                _settle(on, seat, cron, _text(cron, where), found)
    return kept


def _standing(on: Scheduler, slug: str) -> list[dict[str, Any]]:
    """Every live cron aimed at the swarm's front door seat and its slave seat, the listed ones and any other a master
    added."""
    front = front_door.seat(slug)
    seats = (front, slave_seats.slave_seat_address(slug, front))
    targets = [{"kind": "inbox", "address": seat} for seat in seats]
    views: list[dict[str, Any]] = commands.entries(on, "cron")  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    return [view for view in views if any(target in view["targets"] for target in targets)]


def cancel(on: Scheduler, slug: str) -> None:
    """Cancel every standing cron of the swarm, so a stopped swarm keeps no seat cron."""
    with held(on.state, on.name(LOCK), WAIT_S, on.holder):
        _drop(on, _standing(on, slug))


def _ended(store: RedisStore, slug: str) -> bool:
    """Whether the swarm is stopping or stopped; one the store no longer holds is not."""
    try:
        return store.config(slug).state in ENDED
    except SwarmError:
        return False


def _swept(store: RedisStore, on: Scheduler, slug: str) -> bool:
    """Cancel the standing crons an ended swarm still holds because its stop met a held setup lock, and return whether
    none is left. The state is read again under the lock, so a swarm started in between keeps its crons."""
    if not _standing(on, slug):
        return True
    try:
        with held(on.state, on.name(LOCK), 0, on.holder):
            if _ended(store, slug):
                _drop(on, _standing(on, slug))
    except (Busy, commands.CommandError):
        return False
    return True


def _guarded(slug: str, done: str, step: Callable[[], object]) -> None:
    from scripts.events.state import unavailable

    try:
        step()
    except (*unavailable(), SwarmError, Busy, commands.CommandError) as exc:
        print(f"warning: the master seat crons of {slug} were not {done}: {exc}", file=sys.stderr)


def _report(slug: str, kept: list[str]) -> None:
    for line in kept:
        print(f"warning: the master seat crons of {slug} keep the {line}", file=sys.stderr)


def on_start(store: RedisStore, slug: str) -> None:
    """Ensure the seat crons as a swarm starts and warn of each kept without what it needs; a scheduler this host
    cannot reach leaves a warning, never a failed start."""
    _guarded(slug, "ensured", lambda: _report(slug, ensure(scheduler(slug), store.config(slug), Path.home())))


def on_stop(slug: str) -> None:
    """Cancel the seat crons as a swarm stops or closes."""
    _guarded(slug, "cancelled", lambda: cancel(scheduler(slug), slug))


def _join(slug: str, name: str) -> None:
    """Ensure the seat crons, and once more when a lock kept it out for WAIT_S: a master that died left it, and it runs
    out LEASE_SECONDS after it was taken. A swarm start has no second try, since a tick may run it."""
    store = swarms()
    seats = SeatRegistry(store.redis)  # pyright: ignore[reportUnknownMemberType]
    if not front_door.holds(slug, seats.seat_of(name)):
        return
    on = scheduler(slug)
    try:
        kept = ensure(on, store.config(slug), Path.home())
    except Busy:
        left = LEASE_SECONDS - WAIT_S
        print(f"the setup of the seat crons of {slug} is held; trying again in {left} seconds", file=sys.stderr)
        time.sleep(left)
        kept = ensure(on, store.config(slug), Path.home(), AGAIN_S)
    _report(slug, kept)


def on_join(slug: str, name: str) -> None:
    """Ensure the seat crons when the front door master joins; a backend master's join leaves them to the front
    door."""
    if naming.lane_of(name) == MASTER:
        _guarded(slug, "ensured", lambda: _join(slug, name))


def _reports(views: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [view for view in views if view["expression"] == SLAVE_REPORT and view["owner"] == OWNER]


def drop_retired(on: Scheduler, slave: str) -> None:
    """Cancel the retired 30 minute slave report cron the code once aimed at a slave seat, but none while another master
    stands in for the front door."""
    with held(on.state, on.name(LOCK), WAIT_S, on.holder):
        if not _stood_in(on, slave.partition("@")[2]):
            _drop(on, _reports(aimed(on, slave)))


def cancel_slave(on: Scheduler, slave: str) -> None:
    """Cancel the crons a retired slave made by hand on its seat; the standing crons the code owns stay, because the
    seat outlives its agent, and all of them stay while another master stands in for the front door."""
    with held(on.state, on.name(LOCK), WAIT_S, on.holder):
        if not _stood_in(on, slave.partition("@")[2]):
            _drop(on, [view for view in aimed(on, slave) if view["owner"] not in CODE_OWNERS])


def on_slave_placed(slug: str, slave: str) -> None:
    """Cancel the retired report cron a placed slave's seat still holds; a scheduler this host cannot reach leaves a
    warning. It never ensures the standing crons: only swarm start and the front door join do."""
    _guarded(slug, "cancelled", lambda: drop_retired(scheduler(slug), slave))


def on_slave_retired(slug: str, slave: str) -> None:
    """Cancel the crons a retiring slave made by hand on its seat."""
    _guarded(slug, "cancelled", lambda: cancel_slave(scheduler(slug), slave))
