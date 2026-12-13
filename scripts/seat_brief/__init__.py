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
SHARES = {"Handoff": 2, "Latest recap": 1, "Culture": 3, "Canon notes": 2, "Learned notes": 2}
CONTINUITY = ("Handoff", "Latest recap")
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
    parser.set_defaults(read=seat_text)
    commands = parser.add_subparsers(required=True)
    show = commands.add_parser(
        "show", help="Print the seat address this session holds, an empty line when it holds none"
    )
    show.set_defaults(read=address_text)
    brief = commands.add_parser("brief", help="Print culture, continuity and newest notes within a byte budget")
    brief.set_defaults(show=brief_text)
    notes = commands.add_parser("notes", help="Print the notes the brief left out, one page within the byte budget")
    notes.add_argument("--page", type=int, default=1)
    notes.set_defaults(show=notes_page)
    commands.add_parser("handoff", help="Print the seat's whole handoff").set_defaults(show=handoff_text)
    commands.add_parser("recap", help="Print the seat's whole latest recap").set_defaults(show=recap_text)
    checkpoints = commands.add_parser("checkpoints", help="Print newest master interaction records")
    checkpoints.add_argument("--limit", type=int, default=3)
    checkpoints.set_defaults(read=checkpoint_text)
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


def continuity_first(brief: sources.Brief, held: bool) -> tuple[Part, Part, Part]:
    """The clippable parts in the order spare room reaches them; a held recap points at the handoff instead."""
    return (
        Part("Handoff", brief.handoff.strip(), brief.reads.handoff),
        Part("Latest recap", HELD if held else brief.recap.strip(), brief.reads.recap),
        Part("Culture", brief.culture.strip(), brief.reads.culture),
    )


def demands_of(parts: tuple[Part, ...], learned: sources.Learned) -> dict[str, int]:
    """The bytes each labelled part asks for, in the order spare room reaches them."""
    found = {part.label: cost(part.text) for part in parts}
    return found | {"Canon notes": cost("\n".join(learned.canon)), "Learned notes": cost("\n".join(learned.own))}


def fill(demands: dict[str, int], room: int) -> dict[str, int]:
    """Each part's bytes: what it asks up to its reserved share of the room, then the spare handed on in order."""
    total = sum(SHARES[label] for label in demands)
    given = {label: min(demand, room * SHARES[label] // total) for label, demand in demands.items()}
    spare = room - sum(given.values())
    for label, demand in demands.items():
        extra = min(demand - given[label], spare)
        given[label] += extra
        spare -= extra
    return given


def allot(demands: dict[str, int], room: int) -> dict[str, int]:
    """Handoff and latest recap together take at most their share of the room; the other parts share the rest."""
    cap = room * sum(SHARES[label] for label in CONTINUITY) // sum(SHARES.values())
    continuity = fill({label: demands[label] for label in CONTINUITY}, cap)
    others = {label: demand for label, demand in demands.items() if label not in CONTINUITY}
    return continuity | fill(others, room - sum(continuity.values()))


def reserve(
    parts: tuple[Part, ...], demands: dict[str, int], room: int, clipped: frozenset[str] = frozenset()
) -> dict[str, int]:
    """Each part's bytes once the clip line of every part too large for its bytes is reserved first."""
    labelled = {part.label: part for part in parts}
    left = room - sum(clip_cost(labelled[label]) for label in clipped)
    if left < 0:
        raise ValueError("AGENTIHOOKS_SEAT_BRIEF_MAX_BYTES is too small for the clip lines")
    sizes = allot(demands, left)
    over = {label for label in labelled if demands[label] > sizes[label]}
    if over <= clipped:
        return sizes
    return reserve(parts, demands, room, clipped | over)


def sized(brief: sources.Brief, room: int) -> tuple[tuple[Part, Part, Part], dict[str, int]]:
    """The clippable parts and each part's bytes; the recap is held in the handoff only while the handoff prints whole."""
    held = sources.recap_held(brief.recap, brief.handoff)
    parts = continuity_first(brief, held)
    sizes = reserve(parts, demands_of(parts, brief.learned), room)
    if held and cost(parts[0].text) > sizes["Handoff"]:
        parts = continuity_first(brief, False)
        sizes = reserve(parts, demands_of(parts, brief.learned), room)
    return parts, sizes


def fit(part: Part, size: int) -> str:
    """The part whole when it fits, else its head up to its last whole line when that keeps at least half the head,
    otherwise to a character boundary, and the clip line naming the rest."""
    if cost(part.text) <= size:
        return part.text or NONE
    encoded = part.text.encode("utf-8")
    head = encoded[: size + len(NONE)]
    line_end = head.rfind(b"\n")
    kept = (head[:line_end] if line_end * 2 >= len(head) else head).decode("utf-8", errors="ignore").rstrip()
    return "\n".join(filter(None, (kept, clip_line(part, len(encoded) - len(kept.encode("utf-8"))))))


def pick(notes: tuple[str, ...], size: int) -> int:
    """How many of the newest notes fit the size whole, one per line in place of the none placeholder."""
    used = -len(NONE) - len("\n")
    for count, note in enumerate(notes):
        used += len(note.encode("utf-8")) + 1
        if used > size:
            return count
    return len(notes)


def select(brief: sources.Brief, max_bytes: int) -> Shown:
    """What each part prints inside the byte budget and which notes stay out."""
    learned = brief.learned
    total = len(learned.canon) + len(learned.own) + len(learned.data)
    room = max_bytes - len((body(brief.seat, [NONE] * len(LABELS)) + footer(total) + "\n").encode("utf-8"))
    if room < 0:
        raise ValueError("AGENTIHOOKS_SEAT_BRIEF_MAX_BYTES is too small for the seat header, labels and omitted count")
    parts, sizes = sized(brief, room)
    canon, own = pick(learned.canon, sizes["Canon notes"]), pick(learned.own, sizes["Learned notes"])
    printed = {part.label: fit(part, sizes[part.label]) for part in parts}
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
    """The notes in pages that each print within the byte budget; a note larger than a page prints alone on its own
    page and only that page passes the budget."""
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


def checkpoint_text(args: argparse.Namespace, environ: Mapping[str, str]) -> str:
    from scripts.swarm import checkpoints

    if args.limit < 1:
        raise ValueError("checkpoint limit must be positive")
    seat = sources.address(environ)
    if not seat.startswith("master@"):
        return NONE
    return checkpoints.latest(seat.removeprefix("master@"), args.limit) or NONE


def brief_text(brief: sources.Brief, max_bytes: int, *_: object) -> str:
    if not brief.seat.startswith("master@"):
        return render(brief, max_bytes)
    from scripts.swarm import checkpoints

    records = checkpoints.latest(brief.seat.removeprefix("master@"))
    if not records:
        return render(brief, max_bytes)
    part = Part("Checkpoints", records, "agentihooks seat checkpoints")
    prefix = f"Checkpoints:\n{fit(part, max_bytes // 3)}\n"
    return prefix + render(brief, max_bytes - len(prefix.encode("utf-8")))


def notes_page(brief: sources.Brief, max_bytes: int, page: int) -> str:
    """One page of the notes the brief left out, ending with its page line."""
    pages = paged(select(brief, max_bytes).omitted, max_bytes)
    if not 1 <= page <= len(pages):
        raise ValueError(f"page {page} does not exist; the omitted notes fill {len(pages)} pages")
    return "\n".join((*pages[page - 1], page_line(page, len(pages))))


def handoff_text(brief: sources.Brief, *_: object) -> str:
    return brief.handoff.strip() or NONE


def recap_text(brief: sources.Brief, *_: object) -> str:
    return brief.recap.strip() or NONE


def seat_text(args: argparse.Namespace, environ: Mapping[str, str]) -> str:
    """The seat command's text read from the seat's brief, or the no seat line."""
    source = sources.find(environ)
    brief = source.brief() if source else None
    budget = int(environ.get("AGENTIHOOKS_SEAT_BRIEF_MAX_BYTES", str(DEFAULT_MAX_BYTES)))
    return args.show(brief, budget, args.page) if brief else NO_SEAT


def address_text(_: argparse.Namespace, environ: Mapping[str, str]) -> str:
    return sources.address(environ)


def main(argv: list[str], environ: Mapping[str, str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    environ = os.environ if environ is None else environ
    try:
        output = args.read(args, environ)
    except (SwarmError, OSError, ValueError, *store_errors()) as exc:
        print(f"seat brief: {exc}", file=sys.stderr)
        return 1
    print(output)
    return 0
