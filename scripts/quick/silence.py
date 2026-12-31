"""One hour without a response, measured by code for each crew member of a quick swarm, and the replacement in place
that follows it. A sign of life is any hook event of the seat's session. A member is unresponsive when something waits
for it, a room line it has not read, a nudge that never reached it or a turn it never ended, and it gave no sign of
life for an hour since. A member the operator talks to or one inside a tool call that has not returned is never
replaced."""

import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from scripts.quick import paths, recipe, registry, room, seeds
from scripts.quick.layout import MASTER

HOUR_S = 3600
SEEN, TOOLS, REPLACED = "seen.at", "tools.json", "replaced.at"
WORKED, DONE = "worked", "done"
READY = ("idle", "done")
RESPONSIVE, IDLE, UNRESPONSIVE = "responsive", "idle", "unresponsive"
BUSY, OPERATOR, UNKNOWN = "busy", "operator", "unknown"
SENDER = "root-cron"
REPLACEMENT = (
    "{seat} gave no sign of life for {minutes} minutes while {waits}, and code replaced it in place on its pane with "
    "its handoff: {outcome}."
)
HANDOFF = """# Handoff v2
## Intent
Continue the plan of seat {seat} of this quick swarm. Code wrote this handoff: the agent before you gave no sign of life for {minutes} minutes while {waits}, and was replaced in place on its pane.
## Done
- {done} of {total} stages of the plan are ticked; hypothesis, the agent that ticked them confirmed none before it went silent.
## Stopped at
Its last sign of life was at {seen} UTC. Code replaced it at {now} UTC.
## Decisions and promises
None
## Next
- Read the plan, the notes and the learned notes of this seat, then tell the master what you found and continue at the first open stage: {upcoming}
## Read first
- seat:{seat}
<!-- handoff complete -->
"""
Force = Callable[[Path, str], str]


class Panes(Protocol):
    """The herdr reads the measure asks of a pane."""

    def status(self, pane_id: str) -> str:
        """The agent status herdr reports for the pane."""
        ...

    def typed(self, pane_id: str) -> str:
        """Text waiting on the pane's input line."""
        ...

    def bare(self, pane_id: str) -> bool | None:
        """Whether only a shell runs in the pane; None when herdr cannot say."""
        ...


@dataclass(frozen=True)
class Reading:
    """What code measured of one crew member: its state, its last sign of life and since when something waits."""

    seat: str
    state: str
    seen: float
    since: float
    waits: str


def _file(folder: Path, seat: str, name: str) -> Path:
    return paths.seat_dir(folder, seat) / name


def _number(path: Path) -> float:
    try:
        return float(path.read_text().split()[0])
    except (OSError, ValueError, IndexError):
        return 0.0


def _open(folder: Path, seat: str) -> dict[str, Any]:
    return paths.read_object(_file(folder, seat, TOOLS))


def keep(folder: Path, seat: str, moment: str, now: float, call: str = "") -> None:
    """Keep a sign of life of the seat. A tool call that began stands as open until it returns; a prompt or the end of
    the turn closes every one."""
    target = _file(folder, seat, SEEN)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(str(now))
    standing = _open(folder, seat) if moment in (WORKED, DONE) else {}
    if moment == WORKED:
        standing[call or "call"] = now
    else:
        standing.pop(call, None)
    tools = _file(folder, seat, TOOLS)
    if standing:
        tools.write_text(json.dumps(standing))
    else:
        tools.unlink(missing_ok=True)


def seen(folder: Path, seat: str) -> float:
    """The seat's last sign of life, the last hook event of its session; zero while none was ever kept."""
    return _number(_file(folder, seat, SEEN))


def _waiting(folder: Path, seat: str, alive: float) -> tuple[float, str]:
    """Since when the oldest thing waits for the seat and what it is; zero when nothing waits."""
    unread = room.waiting_since(folder, seat)
    nudged = _number(_file(folder, seat, "nudged.at"))
    waits = [(float(unread), "a room message waits for it")] if unread else []
    if nudged > alive:
        waits.append((nudged, "a nudge to it was never answered"))
    return min(waits) if waits else (0.0, "")


def measure(folder: Path, seat: registry.Seat, now: float, panes: Panes | None = None) -> Reading:
    """The reading of one crew member. Without ``panes`` it is read from the seat's files alone; with them a turn that
    never ended waits too, and the operator's text and an open tool call of a working agent are seen. A member that
    never gave a sign of life is unknown: the hour starts at one, never at a seat that was only launched."""
    alive = seen(folder, seat.seat)
    if not alive:
        return Reading(seat.seat, UNKNOWN, 0.0, 0.0, "")
    since, waits = _waiting(folder, seat.seat, alive)
    status = panes.status(seat.pane_id) if panes else ""
    if panes and status not in (*READY, "unknown") and not since:
        since, waits = alive, "its turn never ended"
    started = max(alive, since)
    if not since:
        state = IDLE
    elif now - started <= HOUR_S:
        state = RESPONSIVE
    elif panes is None:
        state = UNRESPONSIVE
    elif panes.bare(seat.pane_id) is not False or status == "unknown":
        state = UNKNOWN
    elif panes.typed(seat.pane_id):
        state = OPERATOR
    elif status == "working" and _open(folder, seat.seat):
        state = BUSY
    else:
        state = UNRESPONSIVE
    return Reading(seat.seat, state, alive, started if since else 0.0, waits)


def crew(swarm: registry.Swarm) -> list[registry.Seat]:
    """The crew members the measure reads: every ready agent seat but the master's."""
    return [
        seat
        for seat in swarm.seats
        if seat.seat != MASTER and seat.state == registry.READY and recipe.kind(seat) != recipe.PROGRAM
    ]


def _clock(at: float) -> str:
    return f"{datetime.fromtimestamp(at, UTC):%Y-%m-%d %H:%M}"


def handoff(folder: Path, reading: Reading, now: float) -> str:
    """The handoff code writes for a member that went silent, unless it left one of its own since its launch; the
    text the successor opens with."""
    target = paths.handoff(folder, reading.seat)
    try:
        own = target.stat().st_mtime > paths.opening(folder, reading.seat).stat().st_mtime
    except OSError:
        own = False
    if own:
        return target.read_text()
    done, total, upcoming = seeds.plan_state(paths.read_text(paths.plan(folder, reading.seat)))
    text = HANDOFF.format(
        seat=reading.seat,
        minutes=int((now - reading.since) // 60),
        waits=reading.waits,
        done=done,
        total=total,
        seen=_clock(reading.seen),
        now=_clock(now),
        upcoming="see the plan" if total else "the seat has no plan yet",
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text)
    return text


def replace(folder: Path, seat: registry.Seat, panes: Panes, now: float, force: Force) -> str:
    """Replace a crew member in place when it is measured unresponsive, once: its successor has an hour of its own.
    The outcome, empty when nothing was done."""
    stamp = _file(folder, seat.seat, REPLACED)
    if now - _number(stamp) <= HOUR_S:
        return ""
    reading = measure(folder, seat, now, panes)
    if reading.state != UNRESPONSIVE:
        return ""
    handoff(folder, reading, now)
    stamp.write_text(str(now))
    outcome = force(folder, seat.seat)
    minutes = int((now - reading.since) // 60)
    told = REPLACEMENT.format(seat=seat.seat, minutes=minutes, waits=reading.waits, outcome=outcome)
    room.post(folder, SENDER, MASTER, told, int(now))
    return f"replaced-{outcome}"


def lines(folder: Path, now: float | None = None) -> str:
    """What code measured of each crew member from the seat files, for the lines that follow a firing."""
    swarm = registry.load(folder)
    at = time.time() if now is None else now
    found = [measure(folder, seat, at) for seat in crew(swarm)] if swarm else []
    if not found:
        return "Crew, measured by code: no ready crew member."
    return "\n".join(["Crew, measured by code:", *(_line(folder, reading, at) for reading in found)])


def _line(folder: Path, reading: Reading, now: float) -> str:
    quiet = int((now - reading.seen) // 60)
    replaced = _number(_file(folder, reading.seat, REPLACED))
    again = f"; replaced in place at {_clock(replaced)} UTC" if replaced else ""
    if reading.state == UNKNOWN:
        return f"- {reading.seat}: no sign of life was kept of it yet{again}."
    if reading.state == IDLE:
        return f"- {reading.seat}: last sign of life {quiet} minutes ago, nothing waits for it{again}."
    if reading.state == RESPONSIVE:
        return f"- {reading.seat}: last sign of life {quiet} minutes ago, {reading.waits}{again}."
    return (
        f"- {reading.seat}: UNRESPONSIVE, no sign of life for {quiet} minutes while {reading.waits}; the five minute "
        "check replaces it in place with its handoff, unless the operator talks to it or it works on a long "
        f"command{again}."
    )
