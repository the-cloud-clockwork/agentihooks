"""The quick swarm registry: one locked file in the quick folder naming each seat's pane, harness and state."""

import contextlib
import dataclasses
import fcntl
import json
import os
import time
from collections.abc import Callable, Generator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from scripts.quick import paths

FILE = "seats.json"
READY = "ready"
PENDING = "handoff"
LAUNCHING = "launching"
BEGAN = "launching.at"
NEXT_NAME = "next-name"
START_LIMIT_S = 900.0


@dataclass(frozen=True)
class Seat:
    """One seat: its column position, name, herdr pane, harness, session name, session id and state."""

    position: int
    seat: str
    pane_id: str
    harness: str
    name: str
    session_id: str = ""
    state: str = READY
    auth: str = "routed"
    account: str = ""
    command: tuple[str, ...] = ()


@dataclass(frozen=True)
class Swarm:
    """A quick swarm: its id, the directory its agents work in and its seats in position order."""

    quick_id: str
    directory: str
    seats: tuple[Seat, ...]

    def seat(self, name: str) -> Seat | None:
        """The seat called ``name``."""
        return next((found for found in self.seats if found.seat == name), None)

    def at_pane(self, pane_id: str) -> Seat | None:
        """The seat whose herdr pane is ``pane_id``."""
        return next((found for found in self.seats if found.pane_id == pane_id), None)


def path(folder: Path) -> Path:
    """The registry file of the quick swarm kept in ``folder``."""
    return folder / FILE


def _seat(data: Any) -> Seat:
    found = Seat(**data)
    return dataclasses.replace(found, command=tuple(found.command))


def _decode(data: Any) -> Swarm:
    seats = tuple(_seat(seat) for seat in data["seats"])
    return Swarm(str(data["quick_id"]), str(data["directory"]), seats)


def load(folder: Path) -> Swarm | None:
    """The quick swarm in ``folder``; None when it has no readable registry."""
    try:
        return _decode(json.loads(path(folder).read_text()))
    except (OSError, ValueError, KeyError, TypeError):
        return None


def save(folder: Path, swarm: Swarm) -> None:
    """Write the registry atomically through a temporary file beside it."""
    target = path(folder)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{FILE}.{os.getpid()}.tmp")
    temporary.write_text(json.dumps(dataclasses.asdict(swarm), indent=2))
    os.replace(temporary, target)


@contextlib.contextmanager
def locked(folder: Path) -> Generator[None, None, None]:
    """Hold an exclusive lock on the registry while it is read, changed and written."""
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / f".{FILE}.lock").open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def _change(folder: Path, name: str, allowed: Callable[[Seat], bool], /, **fields: str) -> Seat | None:
    with locked(folder):
        swarm = load(folder)
        found = swarm.seat(name) if swarm else None
        if swarm is None or found is None or not allowed(found):
            return None
        changed = dataclasses.replace(found, **fields)
        seats = tuple(changed if seat.seat == name else seat for seat in swarm.seats)
        if changed.state == LAUNCHING != found.state:
            _began(folder, name).parent.mkdir(parents=True, exist_ok=True)
            _began(folder, name).write_text(str(time.time()))
        save(folder, dataclasses.replace(swarm, seats=seats))
        return changed


def _began(folder: Path, name: str) -> Path:
    return paths.seat_dir(folder, name) / BEGAN


def _overdue(folder: Path, name: str) -> bool:
    """Whether the seat's start began longer ago than a start can take; the registry's own last change counts for a
    seat with no recorded beginning."""
    text = paths.read_text(_began(folder, name))
    began = float(text) if text else path(folder).stat().st_mtime
    return time.time() - began > START_LIMIT_S


def release(folder: Path, name: str) -> Seat | None:
    """Make a seat pending again whose start was cut off and left it launching; None while a start can still run."""
    return _change(folder, name, lambda seat: seat.state == LAUNCHING and _overdue(folder, name), state=PENDING)


def set_state(folder: Path, name: str, state: str) -> Seat | None:
    """Set the state of the seat called ``name``; None when the swarm or the seat is not there."""
    return _change(folder, name, lambda seat: True, state=state)


def move(folder: Path, name: str, pane_id: str) -> Seat | None:
    """Record the new pane of a seat whose pane was closed; None when the seat is launching or not there."""
    return _change(folder, name, lambda seat: seat.state != LAUNCHING, pane_id=pane_id)


def ask_name(folder: Path, seat: str, name: str) -> None:
    """Keep the session name the seat's next agent starts under; the running one is still ended by the saved name."""
    (paths.seat_dir(folder, seat) / NEXT_NAME).write_text(name)


def give_name(folder: Path, seat: Seat) -> Seat:
    """The launching seat under the name asked for it, or unchanged when none was."""
    asked = paths.seat_dir(folder, seat.seat) / NEXT_NAME
    name = paths.read_text(asked)
    if not name:
        return seat
    named = _change(folder, seat.seat, lambda found: found.state == LAUNCHING, name=name)
    if named is None:
        return seat
    asked.unlink(missing_ok=True)
    return named


def take(folder: Path, name: str, want: str, then: str) -> Seat | None:
    """Move the seat from state ``want`` to ``then`` under the lock; None when it was not in ``want``."""
    return _change(folder, name, lambda seat: seat.state == want, state=then)


def bind(folder: Path, name: str, pane_id: str, session_id: str) -> Seat | None:
    """Record the pane and session a launching seat's new agent runs in; None when the seat is not launching."""
    return _change(folder, name, lambda seat: seat.state == LAUNCHING, pane_id=pane_id, session_id=session_id)


def adopt(folder: Path, name: str, pane_id: str, session_id: str) -> Seat | None:
    """Make the session in ``pane_id`` the seat's ready occupant; None when the seat is launching or not there."""
    return _change(
        folder, name, lambda seat: seat.state != LAUNCHING, pane_id=pane_id, session_id=session_id, state=READY
    )
