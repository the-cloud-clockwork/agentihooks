import os
import re
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from datetime import datetime
from pathlib import Path
from typing import Any, TypeVar
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from scripts.scheduler.core import OPEN, Entry, Scheduler
from scripts.scheduler.lease import held_by
from scripts.scheduler.slots import (
    HIVE,
    LOCAL,
    PLACEMENTS,
    BroadcastSlot,
    InboxSlot,
    QuickSlot,
    Slot,
    SwarmSlot,
    WorkflowSlot,
    swarm_store,
)

T = TypeVar("T")
TARGETS = ("fleet", "swarm", "seat", "session", "workflow")
UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}
SESSION_CRON = (
    "a cron cannot target a session, which ends with its agent: aim it at a seat with --seat SEAT@SLUG"
    " or use a one shot timer"
)


class CommandError(ValueError):
    pass


def connect() -> Scheduler:
    from scripts.scheduler.service import ensure_running

    scheduler = Scheduler()
    ensure_running()
    return scheduler


def target_slot(target: str, name: str = "", case: str = "", placement: str = "", needs: str = "") -> Slot:
    if target not in TARGETS:
        raise CommandError(f"target must be one of {', '.join(TARGETS)}, not {target}")
    if case and target != "workflow":
        raise CommandError("only the workflow target takes a case")
    if (placement or needs) and target != "workflow":
        raise CommandError("only the workflow target takes a placement")
    if target == "fleet":
        if name:
            raise CommandError("the fleet target takes no name")
        return BroadcastSlot()
    if not name:
        raise CommandError(f"the {target} target needs a name")
    if target == "swarm":
        return SwarmSlot(name)
    if target == "workflow":
        return WorkflowSlot(name, _case_file(case), str(Path.cwd()), *_placement(placement, needs))
    from scripts.inbox.seats import is_seat

    if is_seat(name) != (target == "seat"):
        raise CommandError(f"{name} is not a {target} address")
    return _quick_slot(name) or InboxSlot(name)


def _quick_slot(address: str) -> QuickSlot | None:
    """The room and pane of a live quick swarm seat; None for an address of any other kind."""
    from scripts.quick import member

    if not member.ADDRESS.fullmatch(address):
        return None
    found = member.addressed(address, os.environ)
    if found is None:
        raise CommandError(f"{address} is no seat of a live quick swarm on this host")
    return QuickSlot(str(found.folder), found.seat.seat, os.environ.get("HERDR_SOCKET_PATH", ""))


def _placement(placement: str, needs: str) -> tuple[str, tuple[str, ...]]:
    chosen = placement or LOCAL
    if chosen not in PLACEMENTS:
        raise CommandError(f"placement must be local or hive, not {placement}")
    named = tuple(dict.fromkeys(need.strip() for need in needs.split(",") if need.strip()))
    if named and chosen != HIVE:
        raise CommandError("only a hive placement takes needs")
    return chosen, named


def _case_file(case: str) -> str:
    if not case:
        raise CommandError("the workflow target needs a case")
    path = Path(case).resolve()
    if not path.is_file():
        raise CommandError(f"{case} is not a case file")
    return str(path)


def seconds(text: str) -> float:
    match = re.fullmatch(r"(\d+(?:\.\d+)?)([smhd]?)", text.strip())
    if match is None:
        raise CommandError(f"{text} is not a duration such as 90, 90s, 5m or 2h")
    return float(match[1]) * UNITS[match[2] or "s"]


def moment(text: str) -> float:
    try:
        parsed = datetime.fromisoformat(text.strip())
    except ValueError:
        parsed = None
    if parsed is None or parsed.tzinfo is None:
        raise CommandError(f"{text} is not an ISO time with an offset such as 2026-10-18T09:30:00+00:00")
    return parsed.timestamp()


def describe(record: dict[str, Any]) -> dict[str, Any]:
    view = {key: record[key] for key in ("id", "kind", "state", "owner", "payload", "due")}
    view["targets"] = [{k: v for k, v in slot.items() if k not in ("id", "signal")} for slot in record["slots"]]
    if record["kind"] == "cron":
        view["expression"], view["timezone"] = record["expression"], record["timezone"]
    if record["kind"] == "stopwatch":
        view["limit"] = record["delay"]
    return view


def _reachable(scheduler: Scheduler, slot: Slot) -> None:
    if not isinstance(slot, SwarmSlot):
        return
    from scripts.swarm.store import SwarmError

    try:
        swarm_store(scheduler.state).config(slot.slug)
    except SwarmError as exc:
        raise CommandError(str(exc)) from None


def _arm(entry: Entry, slot: Slot, now: float) -> dict[str, Any]:
    signal = entry.limit_reached if entry.record["kind"] == "stopwatch" else entry.timeout
    try:
        signal.connect(slot)
        entry.start(now=now)
    except Exception:
        entry.cancel()
        raise
    return describe(entry.record)


@contextmanager
def _refusal() -> Iterator[None]:
    try:
        yield
    except ValueError as exc:
        raise CommandError(str(exc)) from None


def add_timer(
    scheduler: Scheduler,
    owner: str,
    slot: Slot,
    message: str,
    *,
    delay: float | None = None,
    at: float | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    now = time.time() if now is None else now
    _reachable(scheduler, slot)
    with _refusal():
        entry = scheduler.timer(owner=owner, payload=message, delay=delay, at=at)
    return _arm(entry, slot, now)


def start_stopwatch(
    scheduler: Scheduler, owner: str, slot: Slot, message: str, *, limit: float, now: float | None = None
) -> dict[str, Any]:
    now = time.time() if now is None else now
    _reachable(scheduler, slot)
    with _refusal():
        entry = scheduler.stopwatch(owner=owner, payload=message, limit=limit)
    return _arm(entry, slot, now)


def add_cron(
    scheduler: Scheduler,
    owner: str,
    slot: Slot,
    message: str,
    *,
    expression: str,
    timezone: str = "UTC",
    now: float | None = None,
) -> dict[str, Any]:
    from scripts.inbox.seats import is_seat  # pyright: ignore[reportUnknownVariableType]
    from scripts.swarm.naming import parse  # pyright: ignore[reportUnknownVariableType]

    if isinstance(slot, InboxSlot) and not is_seat(slot.address) and parse(owner) is not None:
        raise CommandError(SESSION_CRON)
    now = time.time() if now is None else now
    _reachable(scheduler, slot)
    try:
        ZoneInfo(timezone)
    except (ValueError, ZoneInfoNotFoundError):
        raise CommandError(f"{timezone} is not a time zone") from None
    with _refusal():
        entry = scheduler.cron(
            owner=owner, payload=message, expression=expression, timezone=timezone, now=now, slot=slot
        )
    return describe(entry.record)


def entries(scheduler: Scheduler, kind: str) -> list[dict[str, Any]]:
    return sorted(
        (describe(record) for record in scheduler.records() if record["kind"] == kind and record["state"] in OPEN),
        key=lambda view: view["due"],
    )


def _get(scheduler: Scheduler, kind: str, entry_id: str) -> Entry:
    try:
        entry = scheduler.get(entry_id)
    except KeyError:
        raise CommandError(f"no {kind} {entry_id}") from None
    if entry.record["kind"] != kind:
        raise CommandError(f"no {kind} {entry_id}")
    return entry


def _open(scheduler: Scheduler, kind: str, entry_id: str) -> Entry:
    entry = _get(scheduler, kind, entry_id)
    state = entry.record["state"]
    if state not in OPEN:
        raise CommandError(f"{kind} {entry_id} is already {state}")
    return entry


def cancel(scheduler: Scheduler, kind: str, entry_id: str) -> dict[str, Any]:
    """Cancel an open schedule of this document. The write itself checks the state, so a row that moves to a swarm's
    document at the same moment is never reported cancelled while its copy still fires."""
    entry = _open(scheduler, kind, entry_id)

    def change(record: dict[str, Any]) -> None:
        if record["state"] not in OPEN:
            raise CommandError(f"{kind} {entry_id} is already {record['state']}")
        record["state"] = "cancelled"
        record.pop("pending", None)

    try:
        scheduler.update(entry_id, change)
    except KeyError:
        raise CommandError(f"no {kind} {entry_id}") from None
    return describe(entry.record)


def _reached(read: Callable[[], T], otherwise: T) -> T:
    """What the swarm store answers, or otherwise, with a warning, while it is silent or refuses this login."""
    from scripts.events import state
    from scripts.swarm.store import SwarmError

    try:
        return read()
    except (SwarmError, *state.unavailable(), *state.refused()) as exc:
        print(f"warning: the schedules of the swarm seats are out of reach: {exc}", file=sys.stderr)
        return otherwise


def seat_home(scheduler: Scheduler, slot: Slot) -> Scheduler:
    """Where a schedule for this target lives: the seat cron document of the swarm a seat names when the swarm store
    indexes that swarm, else this host's scheduler."""
    from scripts.inbox.seats import is_seat
    from scripts.swarm import seat_crons

    if not isinstance(slot, InboxSlot) or not is_seat(slot.address):
        return scheduler
    slug = slot.address.rpartition("@")[2]
    known = _reached(lambda: slug in swarm_store(scheduler.state).slugs(), False)
    return seat_crons.scheduler(slug) if known else scheduler


def _seat_documents(scheduler: Scheduler) -> list[Scheduler]:
    from scripts.swarm import seat_crons

    return _reached(lambda: seat_crons.documents(swarm_store(scheduler.state)), [])


def listed(scheduler: Scheduler, kind: str) -> list[dict[str, Any]]:
    """The open schedules of a kind on this host and in every swarm's seat cron document, the soonest due first."""
    views = [view for on in (scheduler, *_seat_documents(scheduler)) for view in entries(on, kind)]
    return sorted(views, key=lambda view: view["due"])


def holders(scheduler: Scheduler) -> list[dict[str, Any]]:
    """Who holds the dispatch lease, or held it last, of this host's document and of every swarm's seat cron one."""
    now = time.time()
    return [
        {"document": on.key("entries"), **held_by(on.document(), now)}
        for on in (scheduler, *_seat_documents(scheduler))
    ]


def withdraw(scheduler: Scheduler, kind: str, entry_id: str) -> dict[str, Any]:
    """Cancel a schedule wherever it lives, on this host or in a swarm's seat cron document."""
    try:
        return cancel(scheduler, kind, entry_id)
    except CommandError:
        for on in _seat_documents(scheduler):
            with suppress(CommandError):
                return cancel(on, kind, entry_id)
        raise


def stop_stopwatch(scheduler: Scheduler, entry_id: str, *, now: float | None = None) -> dict[str, Any]:
    entry = _open(scheduler, "stopwatch", entry_id)
    entry.stop(now=now)
    return show_stopwatch(scheduler, entry_id)


def show_stopwatch(scheduler: Scheduler, entry_id: str, *, now: float | None = None) -> dict[str, Any]:
    entry = _get(scheduler, "stopwatch", entry_id)
    return {**describe(entry.record), "elapsed": entry.elapsed(now=now)}
