"""Read a seat's culture, continuity and newest notes inside a byte budget."""

import argparse
import os
import sys
from collections.abc import Mapping

from scripts.seat_brief import sources
from scripts.swarm.store import SwarmError, store_errors

NO_SEAT = "seat brief: this session holds no swarm or quick swarm seat, so there are no seat notes to read."
NONE = "none"
LABELS = ("Culture", "Handoff", "Latest recap", "Canon notes", "Learned notes")
DEFAULT_MAX_BYTES = 16000


def build_parser() -> argparse.ArgumentParser:
    """The agentihooks seat command line; brief is its one command and reads only."""
    parser = argparse.ArgumentParser(prog="agentihooks seat", description="Read the seat this session holds.")
    commands = parser.add_subparsers(required=True)
    commands.add_parser("brief", help="Print culture, continuity and newest notes within a byte budget")
    return parser


def body(seat: str, parts: list[str]) -> str:
    lines = [f"Seat {seat}."]
    for label, text in zip(LABELS, parts, strict=True):
        lines.extend((f"{label}:", text))
    return "\n".join(lines)


def clip(text: str, budget: int) -> str:
    encoded = text.encode("utf-8")
    if len(encoded) <= budget:
        return text
    return encoded[: budget - 3].decode("utf-8", errors="ignore") + "..."


def render(brief: sources.Brief, max_bytes: int = DEFAULT_MAX_BYTES) -> str:
    learned = brief.learned
    if isinstance(learned, str):
        learned = sources.Learned(own=(learned.strip(),) if learned.strip() else ())
    command = learned.command or f"agentihooks swarm {brief.seat.rpartition('@')[2]} learned"
    total = len(learned.canon) + len(learned.own) + learned.omitted
    suffix = f" notes omitted; list them with {command}."
    parts = [NONE] * len(LABELS)
    remaining = max_bytes - len((body(brief.seat, parts) + f"\n{total}{suffix}\n").encode("utf-8"))
    if remaining < 0:
        raise ValueError("AGENTIHOOKS_SEAT_BRIEF_MAX_BYTES is too small for the seat header, labels and omitted count")
    for index, text in ((1, brief.handoff), (2, brief.recap), (0, brief.culture)):
        parts[index] = clip(text.strip() or NONE, remaining + len(NONE))
        remaining -= len(parts[index].encode("utf-8")) - len(NONE)
    shown = 0
    full = False
    for index, notes in enumerate((learned.canon, learned.own), 3):
        selected: list[str] = []
        for note in notes:
            cost = len(note.encode("utf-8")) + (1 if selected else -len(NONE))
            if cost > remaining:
                full = True
                break
            selected.append(note)
            remaining -= cost
        parts[index] = "\n".join(selected) or NONE
        shown += len(selected)
        if full:
            break
    return body(brief.seat, parts) + f"\n{total - shown}{suffix}"


def main(argv: list[str], environ: Mapping[str, str] | None = None) -> int:
    build_parser().parse_args(argv)
    environ = os.environ if environ is None else environ
    try:
        source = sources.find(environ)
        brief = source.brief() if source else None
        budget = int(environ.get("AGENTIHOOKS_SEAT_BRIEF_MAX_BYTES", str(DEFAULT_MAX_BYTES)))
        output = render(brief, budget) if brief else NO_SEAT
    except (SwarmError, OSError, ValueError, *store_errors()) as exc:
        print(f"seat brief: {exc}", file=sys.stderr)
        return 1
    print(output)
    return 0
