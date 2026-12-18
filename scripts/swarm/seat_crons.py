"""The standing master seat crons: one code owned list the agentihooks scheduler keeps aimed at the front door's slave
seat, but for the safety nudge kept at the front door seat, ensured when a swarm starts or its front door master joins
and cancelled when the swarm stops or closes."""

import json
import shutil
import sys
from collections.abc import Callable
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
from scripts.swarm_v2 import front_door, slave_seats

OWNER = "agentihooks master seat crons"
SAFETY_OWNER = "agentihooks master safety nudge"
CODE_OWNERS = (OWNER, SAFETY_OWNER)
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
    master: bool = False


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
SLAVE_REPORT = "9,39 * * * *"
CRONS = (
    SeatCron(
        "3,23,53 * * * *",
        "Master loop (seat cron): read agentihooks swarm {slug} status, read agentihooks api --slug {slug} get orders "
        "and act on each order with nothing claimed or in a pull request, clear every focus whose tasks are claimed, "
        "in a pull request or done, except an operator ordered focus, never cleared without his words, "
        "list the urgent tasks and each open pull request of a focused task with what "
        "blocks it and what can run in parallel, put a pull request first in the queue only for an outage fix, "
        "reopen pull request tasks whose "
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
        master=True,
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
        "the code, then file or rank the fix task, or close it as expected load with the evidence. Never kill a "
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


def _settle(on: Scheduler, seat: str, cron: SeatCron, text: str, found: list[dict[str, Any]]) -> None:
    owner = SAFETY_OWNER if cron.master else OWNER
    by_hand = [view for view in found if cron.adopts and view["owner"] not in CODE_OWNERS]
    current = [view for view in found if view["owner"] == owner and view["payload"] == text]
    adopted = next(iter(by_hand + current), None)
    _drop(on, [view for view in found if view is not adopted])
    if adopted is None:
        commands.add_cron(on, owner, InboxSlot(seat), text, expression=cron.expression)  # pyright: ignore[reportUnknownMemberType]


def ensure(on: Scheduler, config: SwarmConfig, home: Path) -> list[str]:
    """Keep each seat cron the swarm wants on the scheduler and return the ones kept without what they need. The
    safety nudge stays aimed at the front door seat, the master's one timer, and replaces one made by hand, so its
    deliveries always stay with the master; every other cron is aimed at the front
    door's slave seat, and its copy on the front door seat is cancelled once the slave seat holds it. A ready cron
    keeps, on its schedule, the first live cron a master made by hand on its seat when it adopts those, else the first
    the code owns whose text is still the code's; the rest are cancelled and a missing one is added. A cron this host
    lacks a payload file or executable for keeps every live cron on its schedule and adds none. A cron the swarm does
    not want, and every cron of a stopping or stopped swarm, is cancelled. A retired drift check cron on either seat and
    the retired slave report cron the code aimed at the slave seat are cancelled."""
    where = place(config, home)
    front = front_door.seat(config.slug)
    side = slave_seats.slave_seat_address(config.slug, front)
    kept: list[str] = []
    with held(on.state, on.name(LOCK), WAIT_S):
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


def cancel(on: Scheduler, slug: str) -> None:
    """Cancel every live cron aimed at the swarm's front door seat and its slave seat, the listed ones and any other a
    master added, so a stopped swarm keeps no seat cron."""
    front = front_door.seat(slug)
    with held(on.state, on.name(LOCK), WAIT_S):
        _drop(on, aimed(on, front) + aimed(on, slave_seats.slave_seat_address(slug, front)))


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


def _reports(views: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [view for view in views if view["expression"] == SLAVE_REPORT and view["owner"] == OWNER]


def drop_retired(on: Scheduler, slave: str) -> None:
    """Cancel the retired 30 minute slave report cron the code once aimed at a slave seat."""
    with held(on.state, on.name(LOCK), WAIT_S):
        _drop(on, _reports(aimed(on, slave)))


def cancel_slave(on: Scheduler, slave: str) -> None:
    """Cancel the crons a retired slave made by hand on its seat; the standing crons the code owns stay, because the
    seat outlives its agent."""
    with held(on.state, on.name(LOCK), WAIT_S):
        _drop(on, [view for view in aimed(on, slave) if view["owner"] not in CODE_OWNERS])


def on_slave_placed(slug: str, slave: str) -> None:
    """Cancel the retired report cron a placed slave's seat still holds; a scheduler this host cannot reach leaves a
    warning. It never ensures the standing crons: only swarm start and the front door join do, on the front door's
    host, because the tick host's scheduler may be another host's and would deliver every cron twice."""
    _guarded(slug, "cancelled", lambda: drop_retired(scheduler(), slave))


def on_slave_retired(slug: str, slave: str) -> None:
    """Cancel the crons a retiring slave made by hand on its seat."""
    _guarded(slug, "cancelled", lambda: cancel_slave(scheduler(), slave))
