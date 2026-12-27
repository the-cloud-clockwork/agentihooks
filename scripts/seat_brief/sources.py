"""Where a seat's brief is read from: the swarm Redis seat store or a quick swarm's seat files."""

import re
import shlex
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from scripts.gates.base import Who
from scripts.handoff import check, transfers
from scripts.inbox import note_age, warrant
from scripts.quick import member, paths
from scripts.quick.layout import MASTER
from scripts.swarm import landing_stop, naming, priming_trace
from scripts.swarm import store as swarm_store

RECAP_SECTIONS = ("Done", "Stopped at", "Next")
DATA = "data"
CANON = "canon"


@dataclass(frozen=True)
class Learned:
    """A seat's notes as printed lines, newest first: shared canon, its own notes and its raw data figures."""

    canon: tuple[str, ...] = ()
    own: tuple[str, ...] = ()
    data: tuple[str, ...] = ()


@dataclass(frozen=True)
class Reads:
    """The command that prints each clippable part whole."""

    culture: str
    handoff: str = "agentihooks seat handoff"
    recap: str = "agentihooks seat recap"


@dataclass(frozen=True)
class Brief:
    """One seat's continuity and atomic learned notes, with the open time limits of a quick master."""

    seat: str
    handoff: str
    culture: str
    recap: str
    learned: Learned
    reads: Reads
    limits: str = ""


class SeatSource(Protocol):
    """A store that holds one seat's context."""

    def brief(self) -> Brief | None: ...


def recap_of(handoff: str) -> str:
    """The recap a Handoff v2 document yields, its Done, Stopped at and Next sections, as the swarm handoff derives it."""
    found = [(heading, check.section(handoff, heading)) for heading in RECAP_SECTIONS]
    return "\n\n".join(f"## {heading}\n{text}" for heading, text in found if text)


def recap_held(recap: str, handoff: str) -> bool:
    """Whether the handoff already carries every section of the recap, so printing the recap again spends bytes twice."""
    sections = [check.section(recap, heading) for heading in RECAP_SECTIONS]
    return any(sections) and all(
        found == check.section(handoff, heading) for found, heading in zip(sections, RECAP_SECTIONS, strict=True)
    )


def read_file(path: Path) -> str:
    """A quick seat file's text, empty when the file does not exist; any other read failure raises its OSError."""
    try:
        return path.read_text()
    except FileNotFoundError:
        return ""


def ordered_notes(notes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        (note for note in notes if not note.get("withheld")),
        key=lambda note: (note["maturity"] == "canon", note.get("at", 0), note.get("number", 0), note.get("seat", "")),
        reverse=True,
    )


def seat_notes(notes: list[dict[str, Any]], seat: str, now: int) -> Learned:
    """The shared canon and the seat's own notes and data, one printed line each, in brief order."""
    kept = [
        (note["maturity"], f"- {note_age.label(note, now)}: {warrant.shown(note)}")
        for note in ordered_notes(notes)
        if note["maturity"] == CANON or note["seat"] == seat
    ]
    return Learned(
        canon=tuple(line for maturity, line in kept if maturity == CANON),
        own=tuple(line for maturity, line in kept if maturity not in (CANON, DATA)),
        data=tuple(line for maturity, line in kept if maturity == DATA),
    )


def quick_notes(text: str) -> Learned:
    separator = r"(?m)(?=^[-*+] )" if re.search(r"(?m)^[-*+] ", text) else r"\n\s*\n"
    blocks = tuple(block.strip() for block in reversed(re.split(separator, text)) if block.strip())
    return Learned(
        canon=tuple(block for block in blocks if block.startswith("- canon: ")),
        own=tuple(block for block in blocks if not block.startswith("- canon: ")),
    )


@dataclass(frozen=True)
class RedisSeat:
    """A swarm seat, read from the swarm Redis store through the agent record of the session's name."""

    slug: str
    name: str
    store: Callable[[], Any]

    def agent(self, store: Any) -> Any:
        """The agent record of the session's name when it holds a seat, else None."""
        name = store.names.resolve(self.name)
        agent: Any = next((found for found in store.agents(self.slug) if found.name == name), None)
        return agent if agent is not None and agent.seat else None

    def address(self) -> str:
        """The seat address the session's agent record holds, empty when it holds none."""
        agent = self.agent(self.store())
        return agent.seat if agent else ""

    def brief(self) -> Brief | None:
        store: Any = self.store()
        agent = self.agent(store)
        if agent is None:
            return None
        recaps: list[dict[str, Any]] = store.memory.recaps(agent.seat)
        held = priming_trace.withhold(
            self.slug,
            {
                "seat": agent.seat,
                "culture": store.culture.get(self.slug),
                "learned": store.memory.scoped(self.slug, agent.seat),
            },
        )
        return Brief(
            seat=agent.seat,
            handoff=store.handoff(self.slug, agent.task) or transfers.last_handoff(store, self.slug, agent.task),  # pyright: ignore[reportUnknownMemberType]
            culture=held["culture"],
            recap=recaps[0]["text"] if recaps else "",
            learned=seat_notes(held["learned"], agent.seat, note_age.now_ms()),
            reads=Reads(culture=f"agentihooks swarm {self.slug} culture show"),
            limits=landing_stop.line(store.redis, landing_stop.now_ms()),
        )


@dataclass(frozen=True)
class QuickSeat:
    """A quick swarm seat, read from its seat folder and the swarm's culture file."""

    found: member.Member

    def brief(self) -> Brief:
        from scripts.swarm import limits

        folder, seat = self.found.folder, self.found.seat.seat
        handoff = read_file(paths.handoff(folder, seat))
        held = limits.status(str(folder), datetime.now(UTC)) if seat == MASTER else ""
        return Brief(
            seat=f"{seat} of quick swarm {self.found.swarm.quick_id}",
            handoff=handoff,
            culture=read_file(paths.culture(folder)),
            recap=recap_of(handoff),
            learned=quick_notes(read_file(paths.learned(folder, seat))),
            reads=Reads(
                f"cat {shlex.quote(str(paths.culture(folder)))}", f"cat {shlex.quote(str(paths.handoff(folder, seat)))}"
            ),
            limits=f"\n{held}" if held else "",
        )


def connect() -> Any:
    """The swarm Redis store the session's environment names."""
    return swarm_store.connect()  # pyright: ignore[reportUnknownMemberType]


def swarm_seat(environ: Mapping[str, str]) -> RedisSeat | None:
    """The swarm seat store of a pinned agent session, None for any other session."""
    who = Who.from_env(environ)  # pyright: ignore[reportUnknownMemberType]
    if who.pinned and naming.lane_of(who.name):
        return RedisSeat(who.swarm, who.name, connect)
    return None


def address(environ: Mapping[str, str]) -> str:
    """The swarm seat address this session holds, empty when it holds none."""
    seat = swarm_seat(environ)
    return seat.address() if seat else ""


def find(environ: Mapping[str, str]) -> SeatSource | None:
    """The store of the seat this session holds: its quick seat, else its swarm seat; None for a standalone session."""
    quick = member.find(environ)
    if quick is not None:
        return QuickSeat(quick)
    return swarm_seat(environ)
