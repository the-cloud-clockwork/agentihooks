"""The session names of a quick crew: the ones its master gives, or the quick id and the seat."""

from collections.abc import Mapping, Sequence
from pathlib import Path

from scripts import aicode_tokens, herdr_host, terminate_agent
from scripts.quick import paths, registry
from scripts.quick.guard import QuickError
from scripts.swarm import naming
from scripts.terminate_agent import Session

RULE = (
    "{name!r} cannot name a session: use lowercase letters, digits and dashes, starting with a letter and ending with "
    "a letter or digit, at most 32 characters, and none of {reserved}"
)
RESERVED = (*aicode_tokens.RESERVED, naming.OPERATOR)
NO_SEAT = "quick swarm {quick_id} has no seat {seat}"
COUNT = "--names holds {given} names for {engineers} engineers"
TWICE = "the name {name} is given twice; every seat needs its own"
SWARM_AGENT = "{name} is the name of a swarm agent; choose another"
LIVE = "the name {name} belongs to a live session, process {pid}; choose another or end that session first"
SAVED = (
    "the name {name} belongs to {seat} of {quick_id}, whose pane {pane} still stands; choose another, or stop that "
    "quick swarm or close the pane"
)


def _sessions() -> list[Session]:
    return getattr(terminate_agent, "sessions")()


def _writable(name: str) -> None:
    if "@" in name or naming.lane_of(name) or naming.PATTERNS["pane"].fullmatch(name):
        raise QuickError(SWARM_AGENT.format(name=name))
    if name in RESERVED or not name or herdr_host.agent_name(name) != name:
        raise QuickError(RULE.format(name=name, reserved=", ".join(RESERVED)))


def _free(name: str, live: Sequence[Session], own_session: str, own_pane: str, environ: Mapping[str, str]) -> None:
    own = {row.process.pid for row in live if own_session and row.session_id == own_session}
    for row in live:
        if row.name and row.process.pid not in own and herdr_host.agent_name(row.name) == name:
            raise QuickError(LIVE.format(name=name, pid=row.process.pid))
    for folder in paths.folders(environ):
        swarm = registry.load(folder)
        for seat in swarm.seats if swarm else ():
            if seat.name == name and seat.pane_id != own_pane and not herdr_host.gone(seat.pane_id, dict(environ)):
                raise QuickError(SAVED.format(name=name, seat=seat.seat, quick_id=folder.name, pane=seat.pane_id))


def crew(
    quick_id: str, seats: Sequence[str], given: str | None, master: str | None, caller: str, environ: Mapping[str, str]
) -> list[str]:
    """The session name of every seat, the master first; a given name that cannot be used is refused."""
    names = [f"{quick_id}-{seat}" for seat in seats]
    chosen: dict[int, str] = {}
    if master is not None:
        chosen[0] = master.strip()
    if given is not None:
        engineers = [name.strip() for name in given.split(",")]
        if len(engineers) != len(seats) - 1:
            raise QuickError(COUNT.format(given=len(engineers), engineers=len(seats) - 1))
        chosen.update(enumerate(engineers, 1))
    if not chosen:
        return names
    names = [chosen.get(position, name) for position, name in enumerate(names)]
    live = _sessions()
    for position, name in chosen.items():
        if names.count(name) > 1:
            raise QuickError(TWICE.format(name=name))
        _writable(name)
        own = ("", "") if position else (environ.get("CLAUDE_CODE_SESSION_ID", ""), caller)
        _free(name, live, *own, environ)
    return names


def renamed(folder: Path, seat_name: str, given: str, environ: Mapping[str, str]) -> str:
    """The new session name of a seat of a crew that is up; one that cannot be used is refused."""
    swarm = registry.load(folder)
    seat = swarm.seat(seat_name) if swarm else None
    if swarm is None or seat is None:
        raise QuickError(NO_SEAT.format(quick_id=folder.name, seat=seat_name))
    name = given.strip()
    if name == seat.name:
        return name
    if any(other.name == name for other in swarm.seats):
        raise QuickError(TWICE.format(name=name))
    _writable(name)
    _free(name, _sessions(), seat.session_id, seat.pane_id, environ)
    return name
