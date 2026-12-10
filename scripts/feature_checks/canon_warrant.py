"""Live check of the canon warrant feature: the refusal turns down canon with no warrant and a warrant below canon,
and the learned and promote commands refuse canon with no warrant before any write and hand a given warrant to the
seat memory with its whitespace collapsed. It prints one line per part and reads no files."""

import argparse
import contextlib
import io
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
OCCUPANT = "master"
AT = 0
BARE = ""
BELOW = "note"
NOTE = {"text": LAW, "maturity": warrant.CANON, "number": 1, "reason": "kept"}
CASES = (
    (warrant.CANON, BARE, warrant.NEEDED, NO_WARRANT),
    (warrant.CANON, WORDS, BARE, NO_WARRANT),
    (BELOW, WORDS, warrant.ONLY_CANON, BELOW_CANON),
    (BELOW, BARE, BARE, BELOW_CANON),
)


class _Memory:
    """A seat memory that keeps the warrant each write hands it and stores nothing."""

    def __init__(self) -> None:
        self.warrants: list[Any] = []

    def learn(self, *note: Any, **fields: Any) -> tuple[int, tuple[int, ...]]:
        self.warrants.append(fields.get("warrant"))
        return len(self.warrants), ()

    def promote(self, *step: Any, **fields: Any) -> dict[str, Any]:
        self.warrants.append(fields.get("warrant"))
        return {"maturity": warrant.CANON}


def _line(part: str, missing: list[str]) -> str:
    """The line for one part: held when nothing is missing, else failing by what is missing."""
    return LACKS.format(part=part, what=" and ".join(missing)) if missing else HELD.format(part=part)


def _refusal() -> str:
    """The refusal itself: canon with no warrant and a warrant below canon are refused, every other write stands."""
    wrong = [what for maturity, held, answer, what in CASES if warrant.refusal(maturity, held) != answer]
    return _line("warrant refusal", list(dict.fromkeys(wrong)))


def _refused(write: Write, memory: _Memory, given: str) -> str:
    """What the command answers a canon write that brings this warrant: its refusal, or nothing when it wrote."""
    args = argparse.Namespace(**NOTE, warrant=given)
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            write(SimpleNamespace(memory=memory), args)
    except SwarmError as refused:
        return str(refused)
    return ""


def _command(part: str, write: Write) -> str:
    """One command: it refuses canon with no warrant before any write and hands a given warrant on, cleaned."""
    memory = _Memory()
    missing = [NO_WARRANT] if _refused(write, memory, "") != warrant.NEEDED or memory.warrants else []
    memory.warrants.clear()
    if _refused(write, memory, SPACED) or memory.warrants != [WORDS]:
        missing.append(CLEANED)
    return _line(part, missing)


def _learn(store: Any, args: argparse.Namespace) -> None:
    learned_cli.learn(store, SEAT, OCCUPANT, args, AT, args.warrant)


def _promote(store: Any, args: argparse.Namespace) -> None:
    learned_cli.promote(store, SEAT, OCCUPANT, args, AT)


def lines() -> list[str]:
    """One line per part of the feature, failing where the part lacks what it must hold."""
    return [_refusal(), _command("learned command", _learn), _command("promote command", _promote)]


def main() -> int:
    found = lines()
    for line in found:
        print(line)
    return int(any(line.startswith("FAIL: ") for line in found))


if __name__ == "__main__":
    sys.exit(main())
