"""Read a seat's culture, continuity and newest notes inside a byte budget."""

import argparse
import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass

from scripts.seat_brief import sources
from scripts.swarm.store import SwarmError, store_errors

NO_SEAT = "seat brief: this session holds no swarm or quick swarm seat, so there are no seat notes to read."
NONE = "none"
LABELS = ("Culture", "Handoff", "Latest recap", "Canon notes", "Learned notes")
SHARES = (2, 1, 3, 2, 2)
DEFAULT_MAX_BYTES = 16000
NOTES = "agentihooks seat notes"
HELD = "Held whole in the handoff above."


@dataclass(frozen=True)
class Part:
    """A part the brief may clip, with the command that prints it whole."""

    label: str
    text: str
    read: str


@dataclass(frozen=True)
class Shown:
    """The printed text of each labelled part and the notes the brief left out, in listing order."""

    parts: tuple[str, ...]
    omitted: tuple[str, ...]


def build_parser() -> argparse.ArgumentParser:
    """The agentihooks seat command line; every command reads only."""
    parser = argparse.ArgumentParser(prog="agentihooks seat", description="Read the seat this session holds.")
    parser.set_defaults(page=1)
    commands = parser.add_subparsers(required=True)
    brief = commands.add_parser("brief", help="Print culture, continuity and newest notes within a byte budget")
    brief.set_defaults(show=brief_text)
    notes = commands.add_parser("notes", help="Print the notes the brief left out, one page within the byte budget")
    notes.add_argument("--page", type=int, default=1)
    notes.set_defaults(show=notes_page)
    commands.add_parser("handoff", help="Print the seat's whole handoff").set_defaults(show=handoff_text)
    commands.add_parser("recap", help="Print the seat's whole latest recap").set_defaults(show=recap_text)
    return parser


def body(seat: str, parts: tuple[str, ...] | list[str]) -> str:
    lines = [f"Seat {seat}."]
    for label, text in zip(LABELS, parts, strict=True):
        lines.extend((f"{label}:", text))
    return "\n".join(lines)


def footer(count: int) -> str:
    return f"\n{count} notes omitted; read them with {NOTES}."


def cost(text: str) -> int:
    """The bytes a part's text adds over the none placeholder the fixed cost already counts."""
    return len(text.encode("utf-8")) - len(NONE) if text else 0


def clip_line(part: Part, dropped: int) -> str:
    return f"{part.label} clipped: {dropped} bytes dropped; read it whole with {part.read}."


def clip_cost(part: Part) -> int:
    """The most bytes the part's clip line and its newline can take, counted before any text is chosen."""
    return len(clip_line(part, len(part.text.encode("utf-8"))).encode("utf-8")) + 1


def continuity_first(brief: sources.Brief) -> tuple[Part, Part, Part]:
    """The clippable parts in the order spare room reaches them; a recap the handoff already carries is not repeated."""
    recap = HELD if sources.recap_held(brief.recap, brief.handoff) else brief.recap.strip()
    return (
        Part("Handoff", brief.handoff.strip(), brief.reads.handoff),
        Part("Latest recap", recap, brief.reads.recap),
        Part("Culture", brief.culture.strip(), brief.reads.culture),
    )


def allot(demands: list[int], room: int) -> list[int]:
    """Each part's bytes: what it asks up to its reserved share, then spare room handed on in part order."""
    given = [min(demand, room * share // sum(SHARES)) for demand, share in zip(demands, SHARES, strict=True)]
    spare = room - sum(given)
    for index, demand in enumerate(demands):
        extra = min(demand - given[index], spare)
        given[index] += extra
        spare -= extra
    return given


def reserve(parts: tuple[Part, ...], demands: list[int], room: int) -> list[int]:
    """Each part's bytes once the clip line of every part too large for its bytes is reserved first."""
    clipped: set[int] = set()
    while True:
        left = room - sum(clip_cost(parts[index]) for index in clipped)
        if left < 0:
            raise ValueError("AGENTIHOOKS_SEAT_BRIEF_MAX_BYTES is too small for the clip lines")
        sizes = allot(demands, left)
        over = {index for index in range(len(parts)) if demands[index] > sizes[index]}
        if over <= clipped:
            return sizes
        clipped |= over


def fit(part: Part, size: int) -> str:
    """The part whole when it fits, else its head up to the last whole line and the clip line naming the rest."""
    if cost(part.text) <= size:
        return part.text or NONE
    encoded = part.text.encode("utf-8")
    head = encoded[: size + len(NONE)]
    kept = (head[: head.rfind(b"\n")] if b"\n" in head else head).decode("utf-8", errors="ignore").rstrip()
    return "\n".join(filter(None, (kept, clip_line(part, len(encoded) - len(kept.encode("utf-8"))))))


def pick(notes: tuple[str, ...], size: int) -> int:
    """How many of the newest notes fit the size whole."""
    used = -len(NONE) - 1
    for count, note in enumerate(notes):
        used += len(note.encode("utf-8")) + 1
        if used > size:
            return count
    return len(notes)


def select(brief: sources.Brief, max_bytes: int) -> Shown:
    """What each part prints inside the byte budget and which notes stay out."""
    learned = brief.learned
    parts = continuity_first(brief)
    total = len(learned.canon) + len(learned.own) + len(learned.data)
    room = max_bytes - len((body(brief.seat, [NONE] * len(LABELS)) + footer(total) + "\n").encode("utf-8"))
    if room < 0:
        raise ValueError("AGENTIHOOKS_SEAT_BRIEF_MAX_BYTES is too small for the seat header, labels and omitted count")
    demands = [*(cost(part.text) for part in parts), cost("\n".join(learned.canon)), cost("\n".join(learned.own))]
    sizes = reserve(parts, demands, room)
    canon, own = pick(learned.canon, sizes[3]), pick(learned.own, sizes[4])
    printed = {part.label: fit(part, size) for part, size in zip(parts, sizes, strict=False)}
    printed["Canon notes"] = "\n".join(learned.canon[:canon]) or NONE
    printed["Learned notes"] = "\n".join(learned.own[:own]) or NONE
    return Shown(tuple(printed[label] for label in LABELS), learned.canon[canon:] + learned.own[own:] + learned.data)


def render(brief: sources.Brief, max_bytes: int = DEFAULT_MAX_BYTES) -> str:
    shown = select(brief, max_bytes)
    return body(brief.seat, shown.parts) + footer(len(shown.omitted))


def page_line(page: int, pages: int) -> str:
    following = f"; read the next with {NOTES} --page {page + 1}" if page < pages else ""
    return f"Page {page} of {pages}{following}."


def paged(notes: tuple[str, ...], max_bytes: int) -> list[tuple[str, ...]]:
    """The notes in pages that each print within the byte budget, a note too large for a page alone on its page."""
    widest = max(len(notes), 1)
    room = max_bytes - len(page_line(widest, widest + 1).encode("utf-8")) - 1
    pages: list[list[str]] = [[]]
    used = 0
    for note in notes:
        size = len(note.encode("utf-8")) + 1
        if pages[-1] and used + size > room:
            pages.append([])
            used = 0
        pages[-1].append(note)
        used += size
    return [tuple(page) for page in pages]


def brief_text(brief: sources.Brief, max_bytes: int, page: int) -> str:
    return render(brief, max_bytes)


def notes_page(brief: sources.Brief, max_bytes: int, page: int) -> str:
    """One page of the notes the brief left out, ending with its page line."""
    pages = paged(select(brief, max_bytes).omitted, max_bytes)
    if not 1 <= page <= len(pages):
        raise ValueError(f"page {page} does not exist; the omitted notes fill {len(pages)} pages")
    return "\n".join((*pages[page - 1], page_line(page, len(pages))))


def handoff_text(brief: sources.Brief, max_bytes: int, page: int) -> str:
    return brief.handoff.strip() or NONE


def recap_text(brief: sources.Brief, max_bytes: int, page: int) -> str:
    return brief.recap.strip() or NONE


def main(argv: list[str], environ: Mapping[str, str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    environ = os.environ if environ is None else environ
    try:
        source = sources.find(environ)
        brief = source.brief() if source else None
        budget = int(environ.get("AGENTIHOOKS_SEAT_BRIEF_MAX_BYTES", str(DEFAULT_MAX_BYTES)))
        output = args.show(brief, budget, args.page) if brief else NO_SEAT
    except (SwarmError, OSError, ValueError, *store_errors()) as exc:
        print(f"seat brief: {exc}", file=sys.stderr)
        return 1
    print(output)
    return 0
