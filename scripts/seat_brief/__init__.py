"""Read a seat's culture, continuity and canon whole, and its newest plain notes inside a byte budget."""

import argparse
import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from scripts.seat_brief import sources
from scripts.swarm.store import SwarmError, Unreachable, store_errors

NO_SEAT = "seat brief: this session holds no swarm or quick swarm seat, so there are no seat notes to read."
UNREACHABLE = "seat brief: the swarm store is unreachable. Run agentihooks seat brief again when it recovers."
NONE = "none"
LABELS = ("Culture", "Handoff", "Latest recap", "Canon notes", "Learned notes")
DEFAULT_MAX_BYTES = 16000
NOTES = "agentihooks seat notes"
CHECKPOINTS = "agentihooks seat checkpoints"
CHECKPOINT_HEADER = "Checkpoints:"
HELD = "Held whole in the handoff above."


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
    brief = commands.add_parser(
        "brief", help="Print culture, continuity and canon whole, and newest notes within a byte budget"
    )
    brief.set_defaults(show=brief_text)
    notes = commands.add_parser("notes", help="Print the notes the brief left out, one page within the byte budget")
    notes.add_argument("--page", type=int, default=1)
    notes.set_defaults(show=notes_page)
    commands.add_parser("handoff", help="Print the seat's whole handoff").set_defaults(show=handoff_text)
    commands.add_parser("recap", help="Print the seat's whole latest recap").set_defaults(show=recap_text)
    checkpoints = commands.add_parser("checkpoints", help="Print newest master interaction records")
    checkpoints.add_argument("--limit", type=int, default=3)
    checkpoints.set_defaults(read=checkpoint_text)
    limits = commands.add_parser("limits", help="Print the operator's open time limits, close, drop or hold one")
    limits.add_argument("action", nargs="?", choices=("close", "drop", "hold"))
    limits.add_argument("id", nargs="?")
    limits.add_argument("reason", nargs="?", default="")
    limits.add_argument("--commit", default="")
    limits.add_argument("--seen", default="")
    limits.add_argument("--slug", default="")
    limits.set_defaults(read=limit_text)
    return parser


def body(seat: str, parts: tuple[str, ...] | list[str]) -> str:
    lines = [f"Seat {seat}."]
    for label, text in zip(LABELS, parts, strict=True):
        lines.extend((f"{label}:", text))
    return "\n".join(lines)


def footer(count: int) -> str:
    return f"\n{count} notes omitted; read them with {NOTES}."


def pick(notes: tuple[str, ...], size: int) -> int:
    """How many of the newest notes fit the size whole, one per line in place of the none placeholder."""
    used = -len(NONE) - len("\n")
    for count, note in enumerate(notes):
        used += len(note.encode("utf-8")) + 1
        if used > size:
            return count
    return len(notes)


def whole_parts(brief: sources.Brief) -> dict[str, str]:
    """Culture, handoff and canon notes whole; the recap whole too unless the present handoff already holds it."""
    held = bool(brief.handoff.strip()) and sources.recap_held(brief.recap, brief.handoff)
    return {
        "Culture": brief.culture.strip() or NONE,
        "Handoff": brief.handoff.strip() or NONE,
        "Latest recap": HELD if held else brief.recap.strip() or NONE,
        "Canon notes": "\n".join(brief.learned.canon) or NONE,
    }


def select(brief: sources.Brief, max_bytes: int) -> Shown:
    """Every part whole and the newest plain notes that fit the room the byte budget has left; the rest stay out."""
    learned = brief.learned
    printed = whole_parts(brief) | {"Learned notes": NONE}
    total = len(learned.own) + len(learned.data)
    fixed = body(brief.seat, [printed[label] for label in LABELS]) + footer(total) + "\n"
    own = pick(learned.own, max_bytes - len(fixed.encode("utf-8")))
    printed["Learned notes"] = "\n".join(learned.own[:own]) or NONE
    return Shown(tuple(printed[label] for label in LABELS), learned.own[own:] + learned.data)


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
    prefix = checkpoint_prefix(brief, max_bytes)
    return with_words(brief, prefix) + render(brief, max_bytes - len(prefix.encode("utf-8"))) + brief.limits


def with_words(brief: sources.Brief, prefix: str) -> str:
    """The checkpoint block with the operator's words of the last day under its header, whole and outside the budget."""
    if not prefix:
        return prefix
    from scripts.swarm import limits

    return prefix.replace("\n", "\n" + limits.block(brief.seat.removeprefix("master@")), 1)


def offline_words(environ: Mapping[str, str]) -> str:
    """A master's operator words from this computer's own files, for when the swarm store cannot be reached."""
    from scripts.swarm import limits, naming

    seat = sources.swarm_seat(environ)
    return limits.block(seat.slug) if seat and naming.lane_of(seat.name) == "master" else ""


def limit_text(args: argparse.Namespace, environ: Mapping[str, str]) -> str:
    """The seat limits command for the swarm the session or the --slug option names, else for its quick swarm."""
    from scripts.quick import member
    from scripts.swarm import limits

    slug = args.slug or environ.get("AGENTIHOOKS_SWARM", "") or member.master_folder(environ)
    return limits.command(args, slug, Path.cwd()) if slug else NO_SEAT


def checkpoint_prefix(brief: sources.Brief, max_bytes: int) -> str:
    """A master seat's checkpoint block within a third of the budget, empty for any other seat or no checkpoints."""
    if not brief.seat.startswith("master@"):
        return ""
    from scripts.swarm import checkpoints

    records = checkpoints.records(brief.seat.removeprefix("master@"), None)
    return checkpoint_block(records, max_bytes // 3) if records else ""


def checkpoint_block(records: list[str], size: int) -> str:
    """The newest checkpoint whole, then the older ones newest first while they fit the size, and the read line."""
    shown = [records[0]]
    used = len(records[0].encode("utf-8"))
    for record in records[1:]:
        used += len(record.encode("utf-8")) + 2
        if used > size:
            break
        shown.append(record)
    left = len(records) - len(shown)
    rest = f"\n{left} older checkpoints left out; read them with {CHECKPOINTS} --limit {len(records)}." if left else ""
    return f"{CHECKPOINT_HEADER}\n" + "\n\n".join(shown) + rest + "\n"


def notes_page(brief: sources.Brief, max_bytes: int, page: int) -> str:
    """One page of the notes the brief left out, ending with its page line."""
    room = max_bytes - len(checkpoint_prefix(brief, max_bytes).encode("utf-8"))
    pages = paged(select(brief, room).omitted, max_bytes)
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
    if budget < 1:
        raise ValueError("AGENTIHOOKS_SEAT_BRIEF_MAX_BYTES must be a positive number of bytes")
    return args.show(brief, budget, args.page) if brief else NO_SEAT


def address_text(_: argparse.Namespace, environ: Mapping[str, str]) -> str:
    return sources.address(environ)


def main(argv: list[str], environ: Mapping[str, str] | None = None) -> int:
    from scripts.gates.first_read import save_brief

    args = build_parser().parse_args(argv)
    environ = os.environ if environ is None else environ
    try:
        output = args.read(args, environ)
    except (SwarmError, OSError, ValueError, *store_errors()) as exc:
        unavailable = argv == ["brief"] and isinstance(exc, (Unreachable, *store_errors()))
        if unavailable:
            print(UNREACHABLE, flush=True)
            words = offline_words(environ)
            print(words, end="", flush=True)
            save_brief(f"{UNREACHABLE}\n{words}", environ)
        print(f"seat brief: {exc}", file=sys.stderr)
        return 0 if unavailable else 1
    print(output)
    if argv == ["brief"]:
        save_brief(f"{output}\n", environ)
    return 0
