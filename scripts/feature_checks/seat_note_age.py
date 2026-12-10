"""Live check of the seat note age feature: seat_notes, learned_lines and the bare label each print a fresh note's
age and mark a note older than 14 days to check before acting. It prints one line per renderer and reads no files."""

import sys

from scripts.inbox import note_age
from scripts.seat_brief import sources
from scripts.swarm import prompt

SEAT = "eng-1@sw"
NOW = 15 * note_age.DAY_MS
FRESH = {"maturity": "note", "text": "fresh note", "at": NOW, "number": 1, "seat": SEAT}
STALE = {"maturity": "canon", "text": "stale note", "at": 0, "number": 2, "seat": "ci-1@sw"}
NEEDLES = ("0 days old", "check before acting")
HELD = "the {renderer} renderer holds the age and the mark"
LACKS = "FAIL: the {renderer} renderer lacks {what}"


def _checked(renderer: str, text: str) -> str:
    missing = [needle for needle in NEEDLES if needle not in text]
    if missing:
        return LACKS.format(renderer=renderer, what=" and ".join(missing))
    return HELD.format(renderer=renderer)


def lines() -> list[str]:
    """One line per renderer, failing where its printed text lacks the fresh age or the stale mark."""
    learned = sources.seat_notes([FRESH, STALE], SEAT, NOW)
    seat_notes_text = "\n".join((*learned.own, *learned.canon))
    learned_lines_text = "\n".join(prompt.learned_lines([FRESH, STALE], NOW))
    label_text = f"{note_age.label(FRESH, NOW)}\n{note_age.label(STALE, NOW)}"
    return [
        _checked("seat_notes", seat_notes_text),
        _checked("learned_lines", learned_lines_text),
        _checked("label", label_text),
    ]


def main() -> int:
    found = lines()
    for line in found:
        print(line)
    return int(any(line.startswith("FAIL: ") for line in found))


if __name__ == "__main__":
    sys.exit(main())
