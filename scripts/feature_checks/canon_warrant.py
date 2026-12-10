"""Live check of the canon warrant feature: the refusal turns down canon with no warrant and a warrant below canon,
and the learned and promote commands refuse canon with no warrant before any write, hand a given warrant to the seat
memory with its whitespace collapsed beside the seat, the occupant and the time of the write, and print it. It prints
one line per part and reads no files."""

import argparse
import contextlib
import io
import json
import sys
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

from scripts.inbox import warrant
from scripts.swarm import learned_cli
from scripts.swarm.store import SwarmError

Write = Callable[[Any, argparse.Namespace], None]

SEAT = "master@sw"
WORDS = 'the operator typed: "caps stay at four"'
SPACED = f"  {WORDS.replace(' ', '  ')}\n"
LAW = "caps stay at four because the operator said so"
HELD = "the {part} holds the canon warrant"
LACKS = "FAIL: the {part} lacks {what}"
NO_WARRANT = "the refusal of canon with no warrant"
BELOW_CANON = "the refusal of a warrant below canon"
CLEANED = "the cleaned warrant on the write"
PRINTED = "the cleaned warrant in what it printed"
OCCUPANT = "master"
AT = 0
BARE = ""
BELOW = "note"
NOTE = {"text": LAW, "maturity": warrant.CANON, "number": 1, "reason": "kept"}
KEPT = {"warrant": WORDS}
LEARNED: tuple[Any, ...] = (SEAT, OCCUPANT, LAW, AT, warrant.CANON, [], KEPT)
PROMOTED: tuple[Any, ...] = (SEAT, NOTE["number"], warrant.CANON, OCCUPANT, NOTE["reason"], AT, KEPT)
CASES = (
    (warrant.CANON, BARE, warrant.NEEDED, NO_WARRANT),
    (warrant.CANON, WORDS, BARE, NO_WARRANT),
    (BELOW, WORDS, warrant.ONLY_CANON, BELOW_CANON),
    (BELOW, BARE, BARE, BELOW_CANON),
)


class _Memory:
    """A seat memory that keeps everything each write hands it and stores nothing."""

    def __init__(self) -> None:
        self.writes: list[tuple[Any, ...]] = []

    def learn(self, *note: Any, **fields: Any) -> tuple[int, tuple[int, ...]]:
        self.writes.append((*note, fields))
        return len(self.writes), ()

    def promote(self, *step: Any, **fields: Any) -> dict[str, Any]:
        self.writes.append((*step, fields))
        return {"maturity": warrant.CANON}


def _line(part: str, missing: list[str]) -> str:
    """The line for one part: held when nothing is missing, else failing by what is missing."""
    return LACKS.format(part=part, what=" and ".join(missing)) if missing else HELD.format(part=part)


def _refusal() -> str:
    """The refusal itself: canon with no warrant and a warrant below canon are refused, every other write stands."""
    wrong = [what for maturity, held, answer, what in CASES if warrant.refusal(maturity, held) != answer]
    return _line("warrant refusal", list(dict.fromkeys(wrong)))


def _answer(write: Write, memory: _Memory, given: str) -> tuple[str, str]:
    """What the command answers a canon write that brings this warrant: its refusal, empty when it wrote, and what
    it printed."""
    args = argparse.Namespace(**NOTE, warrant=given)
    printed = io.StringIO()
    refused = BARE
    try:
        with contextlib.redirect_stdout(printed):
            write(SimpleNamespace(memory=memory), args)
    except SwarmError as exc:
        refused = str(exc)
    return refused, printed.getvalue()


def _shown(printed: str) -> bool:
    """Whether what the command printed is its JSON carrying the cleaned warrant."""
    try:
        return json.loads(printed).get("warrant") == WORDS
    except (ValueError, AttributeError):
        return False


def _command(part: str, write: Write, wrote: tuple[Any, ...]) -> str:
    """One command: it refuses canon with no warrant before any write, hands a given warrant on, cleaned, in the
    one write it makes, and prints it."""
    memory = _Memory()
    refused, _ = _answer(write, memory, BARE)
    bare = refused == warrant.NEEDED and not memory.writes
    memory.writes.clear()
    refused, printed = _answer(write, memory, SPACED)
    handed = refused == BARE and memory.writes == [wrote]
    parts = ((NO_WARRANT, bare), (CLEANED, handed), (PRINTED, _shown(printed)))
    return _line(part, [what for what, held in parts if not held])


def _learn(store: Any, args: argparse.Namespace) -> None:
    learned_cli.learn(store, SEAT, OCCUPANT, args, AT, args.warrant)


def _promote(store: Any, args: argparse.Namespace) -> None:
    learned_cli.promote(store, SEAT, OCCUPANT, args, AT)


def lines() -> list[str]:
    """One line per part of the feature, failing where the part lacks what it must hold."""
    return [
        _refusal(),
        _command("learned command", _learn, LEARNED),
        _command("promote command", _promote, PROMOTED),
    ]


def main() -> int:
    found = lines()
    for line in found:
        print(line)
    return int(any(line.startswith("FAIL: ") for line in found))


if __name__ == "__main__":
    sys.exit(main())
