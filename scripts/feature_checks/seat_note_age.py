"""Live check of the seat note age feature: the seat brief lines, the priming lines, the MCP seat resource and the
bare label each print a fresh note's age unmarked and mark a note 15 days old to check before acting. It prints one
line per renderer and writes nothing; the MCP seat resource reads the wall clock and the local correction index."""

import sys
from importlib import import_module
from types import SimpleNamespace
from typing import Any

from scripts.inbox import note_age
from scripts.seat_brief import sources
from scripts.swarm import prompt

SLUG = "sw"
SEAT = "eng-1@sw"
AGED = 15 * note_age.DAY_MS
FRESH = {"maturity": "note", "text": "fresh note", "number": 1, "seat": SEAT}
STALE = {"maturity": "canon", "text": "stale note", "number": 2, "seat": SEAT}
LABELS = ("note, 0 days old", "canon, 15 days old, check before acting")
LINES = (f"- {LABELS[0]}: fresh note", f"- {LABELS[1]}: stale note")
NAMES = ("the fresh note's unmarked age", "the stale note's marked age")
HELD = "the {renderer} renderer holds the age and the mark"
LACKS = "FAIL: the {renderer} renderer lacks {what}"


def _notes(now: int) -> list[dict[str, Any]]:
    """The fresh note written at the given clock and the stale one written 15 days before it."""
    return [{**FRESH, "at": now}, {**STALE, "at": now - AGED}]


def _checked(renderer: str, printed: list[str], expected: tuple[str, str] = LINES) -> str:
    """The line for one renderer: held when it printed each expected line whole, else failing by what is missing."""
    missing = [name for name, line in zip(NAMES, expected, strict=True) if line not in printed]
    if missing:
        return LACKS.format(renderer=renderer, what=" and ".join(missing))
    return HELD.format(renderer=renderer)


class _Memory:
    """A seat memory that holds the given notes and no recap."""

    def __init__(self, notes: list[dict[str, Any]]) -> None:
        self.notes = notes

    def recaps(self, address: str) -> list[dict[str, Any]]:
        return []

    def learned(self, address: str) -> list[dict[str, Any]]:
        return self.notes


def _resource() -> list[str]:
    """The lines of the MCP seat resource over a seat that holds the two notes, aged against the wall clock."""
    culture: Any = import_module("hooks.mcp.culture")
    store = SimpleNamespace(memory=_Memory(_notes(note_age.now_ms())))
    text: str = culture.seat_text(store, SLUG, SEAT)
    return text.splitlines()


def lines() -> list[str]:
    """One line per renderer, failing where its printed lines lack the fresh age or the stale mark."""
    notes = _notes(AGED)
    learned = sources.seat_notes(notes, SEAT, AGED)
    return [
        _checked("seat_notes", [*learned.own, *learned.canon]),
        _checked("learned_lines", prompt.learned_lines(notes, AGED)),
        _checked("seat_text", _resource()),
        _checked("label", [note_age.label(note, AGED) for note in notes], LABELS),
    ]


def main() -> int:
    found = lines()
    for line in found:
        print(line)
    return int(any(line.startswith("FAIL: ") for line in found))


if __name__ == "__main__":
    sys.exit(main())
