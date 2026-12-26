"""Which quick swarm seat a session occupies: by its launch variables, else by its herdr pane."""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from scripts.quick import paths, registry
from scripts.quick.layout import MASTER

QUICK_ENV = "AGENTIHOOKS_QUICK_SWARM"
SEAT_ENV = "AGENTIHOOKS_QUICK_SEAT"
DIR_ENV = "AGENTIHOOKS_QUICK_DIR"
ADDRESS = re.compile(r"[^@]+@quick-[0-9a-f]{8}")


@dataclass(frozen=True)
class Member:
    """A session's seat in a live quick swarm and the folder that swarm keeps its state in."""

    folder: Path
    swarm: registry.Swarm
    seat: registry.Seat

    @property
    def address(self) -> str:
        """The seat address a schedule is aimed at: the seat name and the quick swarm id."""
        return f"{self.seat.seat}@{self.swarm.quick_id}"


def _by_variables(environ: Mapping[str, str]) -> Member | None:
    folder, name = environ.get(DIR_ENV), environ.get(SEAT_ENV)
    swarm = registry.load(Path(folder)) if folder and name else None
    seat = swarm.seat(str(name)) if swarm else None
    return Member(Path(str(folder)), swarm, seat) if swarm and seat else None


def _by_pane(environ: Mapping[str, str]) -> Member | None:
    pane = environ.get("HERDR_PANE_ID")
    if not pane:
        return None
    for folder in reversed(paths.folders(environ)):
        swarm = registry.load(folder)
        seat = swarm.at_pane(str(pane)) if swarm else None
        if swarm and seat:
            return Member(folder, swarm, seat)
    return None


def find(environ: Mapping[str, str]) -> Member | None:
    """This session's quick seat: by its launch variables, else by its herdr pane in a registered quick swarm."""
    return _by_variables(environ) or _by_pane(environ)


def master_folder(environ: Mapping[str, str]) -> str:
    """The quick folder of the swarm this session is the master of; empty for every other session."""
    found = find(environ)
    return str(found.folder) if found and found.seat.seat == MASTER else ""


def addressed(address: str, environ: Mapping[str, str]) -> Member | None:
    """The seat of a live quick swarm on this host that ``address`` names, written as ``Member.address`` writes it."""
    name, _, quick_id = address.partition("@")
    for folder in paths.folders(environ):
        swarm = registry.load(folder)
        seat = swarm.seat(name) if swarm and swarm.quick_id == quick_id else None
        if swarm and seat:
            return Member(folder, swarm, seat)
    return None


def bind(environ: Mapping[str, str], session_id: str) -> Member | None:
    """Record this session and its herdr pane in the launching seat its seat variables name; None when none was bound."""
    found = _by_variables(environ)
    pane = environ.get("HERDR_PANE_ID")
    if found is None or not pane or not session_id:
        return None
    return _by_variables(environ) if registry.bind(found.folder, found.seat.seat, pane, session_id) else None


def explicit_authentication(session_id: str, environ: Mapping[str, str]) -> bool:
    found = find(environ)
    if found is None:
        return False
    seat = found.seat
    return bool(
        seat.position > 1
        and seat.harness in ("claude", "codex")
        and seat.harness == environ.get("AGENTIHOOKS_TARGET", "claude")
        and seat.session_id
        and seat.session_id == session_id
        and seat.pane_id
        and seat.pane_id == environ.get("HERDR_PANE_ID")
        and (seat.auth == "default" or (seat.auth == "named" and seat.account))
    )
