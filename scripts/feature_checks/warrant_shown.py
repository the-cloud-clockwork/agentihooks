"""Live check of the shown warrant feature: a canon note prints its warrant after its text in the seat brief notes,
the priming notes and the MCP seat resource while a note with no warrant prints the line it printed before, the
learned listing prints six tab separated columns with the marked age and the warrant, and the context hard gate lets a
canon note through with its warrant. It prints one line per part and writes nothing; the MCP seat resource reads
the wall clock and the local correction index."""

import contextlib
import io
import sys
from importlib import import_module
from types import SimpleNamespace
from typing import Any

from scripts.inbox import note_age
from scripts.seat_brief import sources
from scripts.swarm import learned_cli, prompt
from scripts.swarm.store import SwarmError

SLUG = "sw"
SEAT = "eng-1@sw"
NOW = note_age.DAY_MS
WORDS = 'the operator typed: "caps stay at four"'
LAW = {"maturity": "canon", "text": "caps stay at four", "number": 1, "seat": SEAT, "warrant": WORDS}
PLAIN = {"maturity": "note", "text": "plain note", "number": 2, "seat": SEAT}
LINES = (f"- canon, 0 days old: caps stay at four (warrant: {WORDS})", "- note, 0 days old: plain note")
AGED = 15 * note_age.DAY_MS
STALE = "15 days old, check before acting"
ROWS = (f"{SEAT}\t1\tcanon\t{STALE}\tcaps stay at four\t{WORDS}", f"{SEAT}\t2\tnote\t{STALE}\tplain note\t")
NAMES = ("the canon note's warrant after its text", "the plain note's unchanged line")
COLUMNS = ("the canon note's six columns", "the plain note's empty warrant column")
WHOLE = "an end with no refusal"
GATE = ("the canon note with its warrant", "the refusal of a warrant with no maturity")
NOTE = "caps stay at four because the operator said so"
ALLOWED = [NOTE, "--maturity", "canon", "--warrant", WORDS]
REFUSED = [NOTE, "--warrant", WORDS]
HELD = "the {part} holds the shown warrant"
LACKS = "FAIL: the {part} lacks {what}"


def _notes(now: int) -> list[dict[str, Any]]:
    """The warranted canon note and the plain note, both written at this time."""
    return [{**LAW, "at": now}, {**PLAIN, "at": now}]


def _line(part: str, missing: list[str]) -> str:
    """The line for one part: held when nothing is missing, else failing by what is missing."""
    return LACKS.format(part=part, what=" and ".join(missing)) if missing else HELD.format(part=part)


def _missing(printed: list[str], expected: tuple[str, ...], names: tuple[str, ...]) -> list[str]:
    """The name of every expected line that is not among what was printed."""
    return [name for name, line in zip(names, expected, strict=True) if line not in printed]


def _checked(part: str, printed: list[str], expected: tuple[str, ...], names: tuple[str, ...]) -> str:
    """The line for one printing part: every expected line is among what it printed."""
    return _line(part, _missing(printed, expected, names))


class _Memory:
    """A seat memory that holds the given notes and no recap."""

    def __init__(self, notes: list[dict[str, Any]]) -> None:
        self.notes = notes

    def recaps(self, address: str) -> list[dict[str, Any]]:
        return []

    def learned(self, address: str) -> list[dict[str, Any]]:
        return self.notes


def _resource() -> list[str]:
    """The MCP seat resource's lines for the two notes, written now."""
    culture = import_module("hooks.mcp.culture")
    store = SimpleNamespace(memory=_Memory(_notes(note_age.now_ms())))
    text: str = culture.seat_text(store, SLUG, SEAT)
    return text.splitlines()


def _listed() -> tuple[list[str], str]:
    """What the learned listing prints, fifteen days on, for the two notes written at the start of the clock, and
    the refusal it ends with when it leaves a line out, empty when it lists both."""
    printed = io.StringIO()
    refused = ""
    try:
        with contextlib.redirect_stdout(printed):
            learned_cli.listing(_notes(0), AGED)
    except SwarmError as exc:
        refused = f": {exc}"
    return printed.getvalue().splitlines(), refused


def _gate() -> str:
    """The hard gate: a canon note passes with its warrant, a warrant with no maturity does not."""
    recycle = import_module("hooks.context.context_recycle")
    answers = (recycle.learned_step(ALLOWED), not recycle.learned_step(REFUSED))
    return _line("hard gate", [name for name, held in zip(GATE, answers, strict=True) if not held])


def _listing() -> str:
    """The line for the learned listing: failing when a row is missing or when the listing ends with a refusal,
    which the line then carries."""
    printed, refused = _listed()
    return _line("learned listing", [*_missing(printed, ROWS, COLUMNS), *([WHOLE] if refused else [])]) + refused


def lines() -> list[str]:
    """One line per part of the feature, failing where the part lacks what it must print or allow."""
    notes = _notes(NOW)
    learned = sources.seat_notes(notes, SEAT, NOW)
    return [
        _checked("seat_notes renderer", [*learned.own, *learned.canon], LINES, NAMES),
        _checked("learned_lines renderer", prompt.learned_lines(notes, NOW), LINES, NAMES),
        _checked("seat_text renderer", _resource(), LINES, NAMES),
        _listing(),
        _gate(),
    ]


def main() -> int:
    found = lines()
    for line in found:
        print(line)
    return int(any(line.startswith("FAIL: ") for line in found))


if __name__ == "__main__":
    sys.exit(main())
