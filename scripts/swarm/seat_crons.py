"""The standing master seat crons: one code owned list the agentihooks scheduler keeps aimed at the front door seat,
ensured when a swarm starts or its front door master joins and cancelled when the swarm stops or closes."""

import json
import shutil
import sys
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from scripts.inbox.seats import SeatRegistry
from scripts.scheduler import commands
from scripts.scheduler.core import Scheduler
from scripts.scheduler.lease import Busy, held
from scripts.scheduler.slots import InboxSlot
from scripts.swarm import naming, safety_nudge
from scripts.swarm.store import MASTER, RedisStore, SwarmConfig, SwarmError
from scripts.swarm_v2 import front_door

OWNER = "agentihooks master seat crons"
LOCK = "seat-crons-lock"
WAIT_S = 30
ENDED = ("stopping", "stopped")
QUIET = "Write nothing to the operator."
EMAIL_ROOT = ".swarm-progress-notification-email"


@dataclass(frozen=True)
class Place:
    """Where one swarm's seat crons point: its slug and the payload files its duty crons need on this host."""

    slug: str
    sheet: Path
    email: Path
    stall: Path
    readings: Path
    resources: Path


@dataclass(frozen=True)
class SeatCron:
    """One standing master seat cron: its schedule, the prompt it delivers, what this host lacks to run it (None when
    the swarm wants none), the executables it declares and whether a cron a master made by hand stands in for it."""

    expression: str
    prompt: str
    lacks: Callable[[Place], list[str] | None]
    tools: tuple[str, ...] = ()
    adopts: bool = False


def _always(place: Place) -> list[str]:
    return []


def _file(path: Path) -> list[str]:
    return [] if path.is_file() else [str(path)]


def _sheet(place: Place) -> list[str]:
    return _file(place.sheet)


def _stall(place: Place) -> list[str]:
    return _file(place.stall)


def _resources(place: Place) -> list[str]:
    return _file(place.resources)


def _email(place: Place) -> list[str] | None:
    try:
        enabled = json.loads(place.email.read_text()).get("enabled")
    except (OSError, ValueError, AttributeError):
        enabled = None
    if enabled is False:
        return None
    return [] if enabled is True else [f"an enabled {place.email}"]


RETIRED = ("7,37 * * * *",)
CRONS = (
    SeatCron(
        "3,23,53 * * * *",
        "Master loop (seat cron): read agentihooks swarm {slug} status, read agentihooks api --slug {slug} get orders "
        "and act on each order with nothing claimed or in a pull request, clear every focus whose tasks are claimed, "
        "in a pull request or done, except an operator ordered focus, never cleared without his words, "
        "list the urgent tasks and each open pull request of a focused task with what "
        "blocks it and what can run in parallel, queue priority for green unblockers, reopen pull request tasks whose "
        "owner is gone and decide every follow up. Act on each. Only the operator's words clear an order. " + QUIET,
        _always,
        adopts=True,
    ),
    SeatCron(
        "11,41 * * * *",
        "Progress sheet (seat cron): cd {folder} and run {python} {sheet} run; it rewrites the operator progress sheet. "
        "Act on anything it shows stalled. " + QUIET,
        _sheet,
    ),
    SeatCron(
        "13,43 * * * *",
        "Progress email due check (seat cron): run the swarm-progress-notification-email skill's due_check.sh with "
        "{email}. On no stop. On yes follow the skill steps from lock acquire through mark sent. " + QUIET,
        _email,
        ("jq",),
    ),
    SeatCron(
        "17 * * * *",
        safety_nudge.TEXT + ", read agentihooks swarm {slug} status for the last tick pass, the controller, spawns "
        "held, host room and the front door seat, and act on whatever it finds stalled, crashed or stale. " + QUIET,
        _always,
        adopts=True,
    ),
    SeatCron(
        "5,35 * * * *",
        "Progress stall drive (seat cron): read the stall plan {stall} and execute its next unfinished step now; "
        "measure done tasks against tasks added since the last run, active agents and open quota seats, append the "
        "reading to {readings}, and act on whichever plan step the reading shows behind. Never answer with an excuse: "
        "every reading names the blocker and the action taken. " + QUIET,
        _stall,
    ),
    SeatCron(
        "27,57 * * * *",
        "Resource check (seat cron): find CPU and memory leaks, overuse and misuse by agentihooks and the swarm, and "
        "get them fixed. 1) This host: top sampled over a few seconds, docker stats where docker runs, and processes "
        "by RSS and CPU; flag any agentihooks, ledger, hive, controller, scheduler, serena, claude, codex or test "
        "process above one core for ten minutes, any RSS that grew since the last check, orphans with no live owner, "
        "and parallel bursts that saturate the cores. 2) Cluster: kubectl top pods in agentihooks-swarm and the hive "
        "namespaces against their requests and limits, restarts and OOM kills. 3) Compare with the previous reading "
        "in {resources} and append the new one. 4) For every offender: a scouter proves the cause from live data and "
        "the code, then file or rank the fix task, or verdict it as expected load with the evidence. Never kill a "
        "shared ledger server or a live agent's process to cut load. " + QUIET,
        _resources,
        ("top", "kubectl"),
    ),
)


def place(config: SwarmConfig, home: Path) -> Place:
    """The payload files a swarm's duty crons need on this host: the sheet script, stall plan and readings and resource
    readings in the master duty folder of the swarm under the agentihooks home, and the progress email skill's own
    state folder under the home and the swarm repo name."""
    duties = home / ".agentihooks" / "swarm" / config.slug / "master"
    return Place(
        config.slug,
        duties / "progress-sheet" / "progress_sheet.py",
        home / EMAIL_ROOT / Path(config.repo).name / "state.json",
        duties / "stall-plan.md",
        duties / "stall-readings.log",
        duties / "resource-check.log",
    )


def scheduler() -> Scheduler:
    """This host's scheduler, started when it is not running."""
    return commands.connect()


def swarms() -> RedisStore:
    """The swarm store a ledger join reads the swarm and its master seats from."""
    from scripts.swarm import store

    return store.connect()  # pyright: ignore[reportUnknownMemberType]


def aimed(on: Scheduler, seat: str) -> list[dict[str, Any]]:
    from scripts.events.redis_state import RedisStateStore
    from scripts.events.scheduler_state import scheduler_documents

    target = {"kind": "inbox", "address": seat}
    sources: list[Scheduler] = [on]
    if isinstance(on.state, RedisStateStore):
        sources = []
        for state, stored in scheduler_documents(on.state):
            entries = json.loads(stored.value).get("entries", {}).values()
            if any(
                any(slot.get("kind") == "inbox" and slot.get("address") == seat for slot in entry.get("slots", []))
                for entry in entries
            ):
                sources.append(Scheduler(state, namespace=stored.key.removesuffix(".entries")))
    found: list[dict[str, Any]] = []
    for source in sources:
        views: list[dict[str, Any]] = commands.entries(source, "cron")  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        for view in views:
            if target in view["targets"]:
                view["_scheduler"] = source
                found.append(view)
    return sorted(found, key=lambda view: view["due"])


def _shared_guard(on: Scheduler) -> AbstractContextManager[object]:
    from scripts.events.redis_state import RedisStateStore

    state = on.state
    if not isinstance(state, RedisStateStore):
        return nullcontext()
    prefix = state.watch_key.rsplit(":state:", 1)[0]
    shared = RedisStateStore(state.redis, "scheduler", prefix=prefix)
    return held(shared, f"agentihooks.scheduler.{LOCK}", WAIT_S)


def _drop(on: Scheduler, views: list[dict[str, Any]]) -> None:
    for view in views:
        commands.cancel(view.get("_scheduler", on), "cron", view["id"])  # pyright: ignore[reportUnknownMemberType]


def lacking(cron: SeatCron, where: Place) -> list[str] | None:
    """What this host lacks to run the cron, its payload files then its declared executables, or None when the swarm
    wants none."""
    lacked = cron.lacks(where)
    if lacked is None:
        return None
    return lacked + [tool for tool in cron.tools if shutil.which(tool) is None]


def _text(cron: SeatCron, where: Place) -> str:
    return cron.prompt.format(
        slug=where.slug,
        folder=where.sheet.parent,
        sheet=where.sheet,
        email=where.email.parent,
        stall=where.stall,
        readings=where.readings,
        resources=where.resources,
        python=sys.executable,
    )


def _refresh(on: Scheduler, view: dict[str, Any], text: str) -> None:
    source: Scheduler = view.get("_scheduler", on)

    def refresh(entry: dict[str, Any]) -> None:
        if entry["owner"] == OWNER and entry["payload"] == text:
            return
        pending = entry.get("pending")
        if pending is not None:
            pending.setdefault("owner", entry["owner"])
            pending.setdefault("payload", entry["payload"])
        entry["owner"], entry["payload"] = OWNER, text

    source.update(view["id"], refresh)  # pyright: ignore[reportUnknownMemberType]


def _settle(on: Scheduler, seat: str, cron: SeatCron, text: str, found: list[dict[str, Any]]) -> None:
    by_hand = [view for view in found if cron.adopts and view["owner"] != OWNER]
    kept: list[dict[str, Any]] = []
    seen: set[str] = set()
    for view in by_hand:
        source: Scheduler = view.get("_scheduler", on)
        record: dict[str, Any] = source.get(view["id"]).record  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        intent = json.dumps(
            {key: record.get(key) for key in ("owner", "payload", "expression", "timezone", "due", "pending")}
            | {"slots": [{key: value for key, value in slot.items() if key != "id"} for slot in record["slots"]]},
            sort_keys=True,
        )
        if intent not in seen:
            kept.append(view)
            seen.add(intent)
    if not kept and found:
        kept.append(found[0])
        _refresh(on, found[0], text)
    _drop(on, [view for view in found if not any(view is chosen for chosen in kept)])
    if not kept:
        commands.add_cron(on, OWNER, InboxSlot(seat), text, expression=cron.expression)  # pyright: ignore[reportUnknownMemberType]


def ensure(on: Scheduler, config: SwarmConfig, home: Path) -> list[str]:
    """Retain adopted intent and refresh managed payloads without replacing their schedule or pending occurrence."""
    where = place(config, home)
    seat = front_door.seat(config.slug)
    kept: list[str] = []
    with held(on.state, on.name(LOCK), WAIT_S), _shared_guard(on):
        live = aimed(on, seat)
        _drop(on, [view for view in live if view["expression"] in RETIRED])
        for cron in CRONS:
            found = [view for view in live if view["expression"] == cron.expression]
            lacked = None if config.state in ENDED else lacking(cron, where)
            if lacked is None:
                _drop(on, found)
            elif lacked:
                if found:
                    kept.append(f"{cron.expression} cron without {', '.join(lacked)}")
            else:
                _settle(on, seat, cron, _text(cron, where), found)
    return kept


def cancel(on: Scheduler, slug: str) -> None:
    """Cancel every live cron aimed at the swarm's front door seat, the listed ones and any other a master added, so a
    stopped swarm keeps no seat cron."""
    with held(on.state, on.name(LOCK), WAIT_S), _shared_guard(on):
        _drop(on, aimed(on, front_door.seat(slug)))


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
    _guarded(slug, "ensured", lambda: _report(slug, ensure(scheduler(), store.config(slug), Path.home())))


def on_stop(slug: str) -> None:
    """Cancel the seat crons as a swarm stops or closes."""
    _guarded(slug, "cancelled", lambda: cancel(scheduler(), slug))


def _join(slug: str, name: str) -> None:
    store = swarms()
    seats = SeatRegistry(store.redis)  # pyright: ignore[reportUnknownMemberType]
    if front_door.holds(slug, seats.seat_of(name)):
        _report(slug, ensure(scheduler(), store.config(slug), Path.home()))


def on_join(slug: str, name: str) -> None:
    """Ensure the seat crons when the front door master joins. A backend master's join adds none, because each host
    keeps its own scheduler and a second set would deliver every reminder twice."""
    if naming.lane_of(name) == MASTER:
        _guarded(slug, "ensured", lambda: _join(slug, name))
