"""Where a seat's brief is read from: the swarm Redis seat store or a quick swarm's seat files."""

import re
import shlex
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from scripts.gates.base import Who
from scripts.handoff import check, transfers
from scripts.quick import member, paths
from scripts.swarm import naming, priming_trace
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
    checkpoint: str = ""


@dataclass(frozen=True)
class Brief:
    """One seat's continuity and atomic learned notes."""

    seat: str
    handoff: str
    culture: str
    recap: str
    learned: Learned
    reads: Reads
    checkpoint_open: str = ""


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


def seat_notes(notes: list[dict[str, Any]], seat: str) -> Learned:
    """The shared canon and the seat's own notes and data, one printed line each, in brief order."""
    kept = [
        (note["maturity"], f"- {note['maturity']}: {note['text']}")
        for note in ordered_notes(notes)
        if note["maturity"] == CANON or note["seat"] == seat
    ]
    return Learned(
        canon=tuple(line for maturity, line in kept if maturity == CANON),
        own=tuple(line for maturity, line in kept if maturity not in (CANON, DATA)),
        data=tuple(line for maturity, line in kept if maturity == DATA),
    )


def checkpoint_lines(checkpoints: list[dict[str, Any]]) -> str:
    """The newest checkpoint's open items, one per unresolved item; empty when there is no checkpoint."""
    if not checkpoints:
        return ""
    lines = [
        f"- {item['text']} (owner: {item.get('owner') or 'unassigned'})"
        for item in checkpoints[-1].get("open", [])
        if not item.get("resolved")
    ]
    return "\n".join(lines)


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

    def brief(self) -> Brief | None:
        store: Any = self.store()
        name = store.names.resolve(self.name)
        agent: Any = next((found for found in store.agents(self.slug) if found.name == name), None)
        if agent is None or not agent.seat:
            return None
        recaps: list[dict[str, Any]] = store.memory.recaps(agent.seat)
        checkpoints = store.memory.checkpoints(agent.seat)
        held = priming_trace.withhold(
            self.slug,
            {
                "seat": agent.seat,
                "culture": store.culture.get(self.slug),
                "learned": store.memory.scoped(self.slug, agent.seat),
            },
        )
        checkpoint_read = (
            f"agentihooks swarm {self.slug} checkpoint show {len(checkpoints)}"
            if checkpoints
            else f"agentihooks swarm {self.slug} checkpoint list"
        )
        return Brief(
            seat=agent.seat,
            handoff=store.handoff(self.slug, agent.task) or transfers.last_handoff(store, self.slug, agent.task),  # pyright: ignore[reportUnknownMemberType]
            culture=held["culture"],
            recap=recaps[0]["text"] if recaps else "",
            learned=seat_notes(held["learned"], agent.seat),
            reads=Reads(culture=f"agentihooks swarm {self.slug} culture show", checkpoint=checkpoint_read),
            checkpoint_open=checkpoint_lines(checkpoints),
        )


@dataclass(frozen=True)
class QuickSeat:
    """A quick swarm seat, read from its seat folder and the swarm's culture file."""

    found: member.Member

    def brief(self) -> Brief:
        folder, seat = self.found.folder, self.found.seat.seat
        handoff = read_file(paths.handoff(folder, seat))
        return Brief(
            seat=f"{seat} of quick swarm {self.found.swarm.quick_id}",
            handoff=handoff,
            culture=read_file(paths.culture(folder)),
            recap=recap_of(handoff),
            learned=quick_notes(read_file(paths.learned(folder, seat))),
            reads=Reads(
                f"cat {shlex.quote(str(paths.culture(folder)))}", f"cat {shlex.quote(str(paths.handoff(folder, seat)))}"
            ),
        )


def connect() -> Any:
    """The swarm Redis store the session's environment names."""
    return swarm_store.connect()  # pyright: ignore[reportUnknownMemberType]


def find(environ: Mapping[str, str]) -> SeatSource | None:
    """The store of the seat this session holds: its quick seat, else its swarm seat; None for a standalone session."""
    quick = member.find(environ)
    if quick is not None:
        return QuickSeat(quick)
    who = Who.from_env(environ)  # pyright: ignore[reportUnknownMemberType]
    if who.pinned and naming.lane_of(who.name):
        return RedisSeat(who.swarm, who.name, connect)
    return None
