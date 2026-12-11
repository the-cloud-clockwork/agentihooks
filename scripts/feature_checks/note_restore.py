"""Live check of the one time restore of wrongly superseded learned notes: of the notes the register retired for a
later note of their seat, only those whose cosine to that note is under the similarity floor are found, and a seat
with room for one note below canon takes its canon note and its insight note and leaves the plain one retired. It
prints one line per part, reads no files and writes nothing outside process memory."""

import sys
from types import SimpleNamespace
from typing import Any

from scripts.instruction_register.model import Floors, Vector
from scripts.swarm import learned_restore

HELD = "the {part} holds"
LACKS = "FAIL: the {part} lacks {what}"
SEAT = "eng-1@sw"
WRITER = "engineer"
SAME: Vector = (1.0, 0.0)
CLOSE: Vector = (4.0, 3.0)
DISTANT: Vector = (3.0, 4.0)
RECORD = {"by": WRITER, "reason": "superseded by learned note 5", "at": 5, "successor": 5}
NOTES: list[dict[str, Any]] = [
    {"occupant": WRITER, "text": "canon", "at": 1, "maturity": "canon", "retired": RECORD},
    {"occupant": WRITER, "text": "plain", "at": 2, "maturity": "note", "retired": RECORD},
    {"occupant": WRITER, "text": "insight", "at": 3, "maturity": "insight", "retired": RECORD},
    {"occupant": WRITER, "text": "close", "at": 4, "maturity": "note", "retired": RECORD},
    {"occupant": WRITER, "text": "same", "at": 5, "maturity": "note"},
]
EMBEDDED = {"canon": DISTANT, "plain": DISTANT, "insight": DISTANT, "close": CLOSE, "same": SAME}


def _scoped(slug: str, address: str, *, all_seats: bool, retired: bool) -> list[dict[str, Any]]:
    """The seat memory's read of the swarm's notes: the retired ones, or the live ones."""
    listed = [{**note, "seat": SEAT, "number": number} for number, note in enumerate(NOTES, 1)]
    return [note for note in listed if ("retired" in note) == retired]


def _learned(address: str) -> list[dict[str, Any]]:
    """The seat memory's read of one seat's notes."""
    return NOTES


def _room(address: str) -> int:
    """The seat memory's count of the notes below canon the seat still takes."""
    return 1


def _memory() -> Any:
    return SimpleNamespace(scoped=_scoped, learned=_learned, room=_room)


def _line(part: str, missing: list[str]) -> str:
    return LACKS.format(part=part, what=", ".join(missing)) if missing else HELD.format(part=part)


def _judgment() -> str:
    """learned_restore.unrelated: of four superseded notes only the three under the floor are found."""
    found, read, unjudged = learned_restore.unrelated(_memory(), "sw", EMBEDDED.__getitem__, Floors().similarity)
    checks = (
        ("every superseded note read", read == 4 and unjudged == 0),
        ("only the notes under the floor found", [item.note["number"] for item in found] == [1, 2, 3]),
    )
    return _line("restore judgment", [what for what, held in checks if not held])


def _cap() -> str:
    """learned_restore.split: a seat with room for one note takes canon and insight and leaves the plain note."""
    listed = _scoped("sw", "", all_seats=True, retired=True)[:3]
    found = [learned_restore.Unrelated(note, 5, 0.6, DISTANT) for note in listed]
    restoring, left = learned_restore.split(_memory(), found)
    checks = (
        ("the canon and the insight note restored", [item.note["number"] for item in restoring] == [1, 3]),
        ("the plain note left retired", [item.note["number"] for item in left] == [2]),
    )
    return _line("restore at the cap", [what for what, held in checks if not held])


def lines() -> list[str]:
    """One line per part of the feature, failing where the part lacks what it must hold."""
    return [_judgment(), _cap()]


def main() -> int:
    found = lines()
    for line in found:
        print(line)
    return int(any(line.startswith("FAIL: ") for line in found))


if __name__ == "__main__":
    sys.exit(main())
