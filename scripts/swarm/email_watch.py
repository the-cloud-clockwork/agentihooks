"""The watch over the operator's progress email: a cron on the host that holds the email's state tells the front door
master, once a missed round, that the email is late, so it never hangs on the one busy slave that sends it."""

import json
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from scripts.scheduler import commands
from scripts.scheduler.slots import CallableSlot, swarm_store

if TYPE_CHECKING:
    from scripts.events.bus import StateStore
    from scripts.scheduler.core import Scheduler

OWNER = "agentihooks progress email watch"
CRON = "*/5 * * * *"
GRACE_S = 1800
HOUR_S = 3600
LATE = (
    "The operator's progress email is more than half an hour late (progress email watch): the last one went out at "
    "{last} and one is due every {hours:g} hours. Send it now from your own seat, do not leave it to your slave: run the "
    "swarm-progress-notification-email skill's due_check.sh with {folder}. On yes follow the skill steps from lock "
    "acquire through mark sent. On no it went out meanwhile, so close this item. Write nothing else to the operator."
)


@dataclass(frozen=True)
class Round:
    """The newest round of the email that is late: when the last one went out, how many were missed since and how many
    hours apart they are."""

    last: str
    missed: int
    hours: float


def _read(path: Path) -> dict[str, Any]:
    found: Any = json.loads(path.read_text()) if path.is_file() else {}
    return cast(dict[str, Any], found) if isinstance(found, dict) else {}


def late(state: Path, now: float) -> Round | None:
    """The round that is over GRACE_S late, None while the email is off or on time. An email never sent counts from the
    moment its state was written."""
    kept = _read(state)
    if kept.get("enabled") is not True or not kept.get("cadence_hours"):
        return None
    hours = float(kept["cadence_hours"])
    last = str(_read(state.with_name("history.json")).get("last_sent") or "")
    since = datetime.fromisoformat(last).timestamp() if last else state.stat().st_mtime
    missed = int((now - since - GRACE_S) // (hours * HOUR_S))
    return Round(last or "no time yet", missed, hours) if missed > 0 else None


def check(event: dict[str, Any], delivery_id: str, state: "StateStore") -> None:
    """Tell the front door seat of a running swarm about a late round, with an item id fixed by that round."""
    from scripts.inbox.outbox import stable_id
    from scripts.inbox.store import Gone, InboxStore
    from scripts.swarm.seat_crons import ENDED
    from scripts.swarm_v2 import front_door

    watched = json.loads(event["payload"])
    slug, path = str(watched["slug"]), Path(watched["state"])
    try:
        found = late(path, event["fired_at"])
    except ValueError as exc:
        print(f"progress email watch of {slug} read nothing from {path.parent}: {exc}", file=sys.stderr)
        return
    store = swarm_store(state)
    if found is None or slug not in store.slugs() or store.config(slug).state in ENDED:
        return
    inbox = InboxStore(store.redis, keep_seat=True)
    item = stable_id(OWNER, slug, found.last, str(found.missed))
    try:
        inbox.locate(item)
    except Gone:
        text = LATE.format(last=found.last, hours=found.hours, folder=path.parent)
        inbox.send(OWNER, front_door.seat(slug), text, item_id=item)


def keep(host: "Scheduler", slug: str, state: Path | None) -> None:
    """Keep one watch of the swarm on the host's scheduler, reading the email state given, or none without one."""
    payload = json.dumps({"slug": slug, "state": str(state)})
    schedules, callables = cast(Any, commands), cast(Any, CallableSlot)
    views: list[dict[str, Any]] = schedules.entries(host, "cron")
    live = [view for view in views if view["owner"] == OWNER and json.loads(view["payload"])["slug"] == slug]
    kept = next((view for view in live if state and view["payload"] == payload), None)
    for view in live:
        if view is not kept:
            schedules.cancel(host, "cron", view["id"])
    if state and kept is None:
        schedules.add_cron(host, OWNER, callables.from_callback(check), payload, expression=CRON)
