"""Live check of the canon warrant feature: the refusal turns down canon with no warrant and a warrant below canon,
the learned and promote commands refuse canon with no warrant before any write and hand a given warrant to the seat
memory with its whitespace collapsed, and the seat brief and priming renderers print it after the canon note's text.
It prints one line per part and reads no files."""

import argparse
import contextlib
import io
import sys
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

from scripts.inbox import warrant
from scripts.seat_brief import sources
from scripts.swarm import learned_cli, prompt
from scripts.swarm.store import SwarmError

Write = Callable[[Any, argparse.Namespace], None]

SEAT = "master@sw"
WORDS = 'the operator typed: "caps stay at four"'
SPACED = f"  {WORDS.replace(' ', '  ')}\n"
LAW = "caps stay at four because the operator said so"
NOTE = {"maturity": warrant.CANON, "text": LAW, "at": 0, "number": 1, "seat": SEAT, "warrant": WORDS}
PRINTED = f"{LAW} Warrant: {WORDS}"
HELD = "the {part} holds the canon warrant"
LACKS = "FAIL: the {part} lacks {what}"
NO_WARRANT = "the refusal of canon with no warrant"
BELOW_CANON = "the refusal of a warrant below canon"
CLEANED = "the cleaned warrant on the write"
AFTER_TEXT = "the warrant after the canon text"


class _Memory:
    """A seat memory that keeps the warrant each write hands it and stores nothing."""

    def __init__(self) -> None:
        self.warrants: list[str] = []

    def learn(self, *note: Any, **fields: Any) -> tuple[int, tuple[int, ...]]:
        self.warrants.append(fields.get("warrant", ""))
        return 1, ()

    def promote(self, *step: Any, **fields: Any) -> dict[str, Any]:
        self.warrants.append(fields.get("warrant", ""))
        return {"maturity": warrant.CANON}


def _line(part: str, missing: list[str]) -> str:
    """The line for one part: held when nothing is missing, else failing by what is missing."""
    return LACKS.format(part=part, what=" and ".join(missing)) if missing else HELD.format(part=part)


def _refusal() -> str:
    """The refusal itself: canon with no warrant and a warrant below canon are refused, every other write stands."""
    canon = warrant.refusal(warrant.CANON, "") == warrant.NEEDED and not warrant.refusal(warrant.CANON, WORDS)
    below = warrant.refusal("note", WORDS) == warrant.ONLY_CANON and not warrant.refusal("note", "")
    return _line("warrant refusal", [what for what, held in ((NO_WARRANT, canon), (BELOW_CANON, below)) if not held])


def _refused(write: Write, memory: _Memory, given: str) -> str:
    """What the command answers a canon write that brings this warrant: its refusal, or nothing when it wrote."""
    args = argparse.Namespace(text=LAW, maturity=warrant.CANON, number=1, reason="kept", warrant=given)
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


def _renderer(part: str, printed: list[str]) -> str:
    """One renderer: some printed line carries the canon note's text followed by its warrant."""
    return _line(part, [] if any(PRINTED in line for line in printed) else [AFTER_TEXT])


def lines() -> list[str]:
    """One line per part of the feature, failing where the part lacks what it must hold."""
    return [
        _refusal(),
        _command("learned command", lambda store, args: learned_cli.learn(store, SEAT, "master", args, 0)),
        _command("promote command", lambda store, args: learned_cli.promote(store, SEAT, "master", args, 0)),
        _renderer("seat_notes renderer", list(sources.seat_notes([NOTE], SEAT, 0).canon)),
        _renderer("learned_lines renderer", prompt.learned_lines([NOTE], 0)),
    ]


def main() -> int:
    found = lines()
    for line in found:
        print(line)
    return int(any(line.startswith("FAIL: ") for line in found))


if __name__ == "__main__":
    sys.exit(main())
