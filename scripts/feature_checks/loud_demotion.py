"""Live check of the loud demotion feature: the seat memory lowers a learned note's maturity or retires it only with
a reason, loudly refusing an equal or higher target, a retired note, a missing or self or already retired successor,
the demote and retire commands hand their one write on and print it, the retired listing carries who, why and the
successor, and a supersession records the successor beside its reason. It prints one line per part, reads no files
and writes nothing outside process memory."""

import argparse
import contextlib
import io
import json
import sys
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

from scripts.inbox import seats
from scripts.instruction_register import swarm_sources
from scripts.instruction_register.model import Instruction
from scripts.swarm import learned_cli
from scripts.swarm.store import SwarmError

HELD = "the {part} holds loud demotion"
LACKS = "FAIL: the {part} lacks {what}"
SEAT = "eng-1@sw"
OCCUPANT = "master"
WORDS = 'the operator typed: "caps stay at four"'
DEMOTED = {"from": "canon", "to": "insight", "by": OCCUPANT, "reason": "stale", "at": 7, "warrant": WORDS}
DEMOTE_ARGS = argparse.Namespace(number=3, maturity="insight", reason="stale")
RETIRE_ARGS = argparse.Namespace(number=4, reason="stale", successor=2)
RETIRE_ARGS_BARE = argparse.Namespace(number=4, reason="stale", successor=None)
ROW_WITH_SUCCESSOR = f"{SEAT}\t1\tnote\tmaster\tstale note\t2\tkept a lesson"
ROW_WITHOUT_SUCCESSOR = f"{SEAT}\t2\tnote\tmaster\told\t\tkept another"
NOTES_RETIRED = [
    {
        "seat": SEAT,
        "number": 1,
        "maturity": "note",
        "text": "kept a lesson",
        "retired": {"by": "master", "reason": "  stale   note  ", "at": 1, "successor": 2},
    },
    {
        "seat": SEAT,
        "number": 2,
        "maturity": "note",
        "text": "kept another",
        "retired": {"by": "master", "reason": "old", "at": 1},
    },
]


class _Redis:
    """A redis standing in for its list commands: one dict of JSON lines per key, read directly or through a
    pipeline."""

    def __init__(self) -> None:
        self.lists: dict[str, list[str]] = {}

    def lrange(self, key: str, start: int, end: int) -> list[str]:
        items = self.lists.get(key, [])
        return items[start:] if end == -1 else items[start : end + 1]

    def lindex(self, key: str, index: int) -> str | None:
        items = self.lists.get(key, [])
        return items[index] if -len(items) <= index < len(items) else None

    def pipeline(self) -> "_Pipe":
        return _Pipe(self)


class _Pipe:
    """The pipeline methods SeatMemory and NoteSource use: watch, multi and hdel do nothing, the rest read or write the
    redis's own lists."""

    def __init__(self, redis: _Redis) -> None:
        self.redis = redis

    def __enter__(self) -> "_Pipe":
        return self

    def __exit__(self, *exc: Any) -> None:
        return None

    def watch(self, *keys: str) -> None:
        return None

    def multi(self) -> None:
        return None

    def lrange(self, key: str, start: int, end: int) -> list[str]:
        return self.redis.lrange(key, start, end)

    def lindex(self, key: str, index: int) -> str | None:
        return self.redis.lindex(key, index)

    def lset(self, key: str, index: int, value: str) -> None:
        self.redis.lists[key][index] = value

    def hdel(self, name: str, key: str) -> int:
        return 0

    def execute(self) -> list[Any]:
        return []


class _Memory:
    """A seat memory that keeps everything each write hands it and answers with a fixed demoted step."""

    def __init__(self) -> None:
        self.writes: list[tuple[Any, ...]] = []

    def demote(self, *given: Any, **fields: Any) -> dict[str, Any]:
        self.writes.append((*given, fields))
        return {"maturity": "insight", "demotions": [DEMOTED]}

    def retire(self, *given: Any, **fields: Any) -> None:
        self.writes.append((*given, fields))


def _seeded(notes: list[dict[str, Any]]) -> tuple[seats.SeatMemory, str]:
    """A seat memory over a fresh fake redis, already holding these notes under one seat."""
    memory = seats.SeatMemory(_Redis())
    key = memory.key(SEAT, "learned")
    memory.redis.lists[key] = [json.dumps(note) for note in notes]
    return memory, key


def _line(part: str, missing: list[str]) -> str:
    """The line for one part: held when nothing is missing, else failing by what is missing."""
    return LACKS.format(part=part, what=" and ".join(missing)) if missing else HELD.format(part=part)


def _refused(call: Callable[[], Any]) -> bool:
    """Whether calling this raises the seat memory's refusal."""
    try:
        call()
    except seats.SeatError:
        return True
    return False


def _blocked(memory: seats.SeatMemory, key: str, number: int, index: int, maturity: str, reason: str) -> bool:
    """Whether demoting this note is refused and leaves its stored row untouched."""
    before = memory.redis.lindex(key, index)
    try:
        memory.demote(SEAT, number, maturity, "master", reason, 5)
    except seats.SeatError:
        return memory.redis.lindex(key, index) == before
    return False


def _parsed(printed: str) -> Any:
    """What a command printed, parsed as JSON, or nothing when it printed none."""
    try:
        return json.loads(printed)
    except ValueError:
        return None


def _demote_part() -> str:
    """The seat memory's demote: a canon note with a warrant lowered to insight holds the new maturity and the
    recorded step with the lost warrant, and drops the warrant field; an equal target, a retired note and a blank
    reason are each refused with nothing written."""
    memory, key = _seeded(
        [
            {"occupant": "o", "text": "a", "at": 0, "maturity": seats.CANON, "warrant": WORDS},
            {"occupant": "o", "text": "b", "at": 0, "maturity": "note"},
            {
                "occupant": "o",
                "text": "c",
                "at": 0,
                "maturity": "insight",
                "retired": {"by": "x", "reason": "r", "at": 0},
            },
            {"occupant": "o", "text": "d", "at": 0, "maturity": seats.CANON},
        ]
    )
    entry: dict[str, Any] = {}
    try:
        entry = memory.demote(SEAT, 1, "insight", "master", "stale", 5)
    except seats.SeatError:
        pass
    step: dict[str, Any] = entry.get("demotions", [{}])[-1] if entry else {}
    checks: tuple[tuple[str, bool], ...] = (
        (
            "the recorded step",
            entry.get("maturity") == "insight" and step.get("to") == "insight" and step.get("by") == "master",
        ),
        ("the lost warrant on the step", step.get("warrant") == WORDS),
        ("the dropped warrant", bool(entry) and "warrant" not in entry),
        ("the refusal of an equal target", _blocked(memory, key, 2, 1, "note", "stale")),
        ("the refusal of a retired note", _blocked(memory, key, 3, 2, "data", "stale")),
        ("the refusal of a blank reason", _blocked(memory, key, 4, 3, "insight", "")),
    )
    return _line("seat memory demote", [what for what, held in checks if not held])


def _retire_part() -> str:
    """The seat memory's retire: the record carries the successor when one is given and exactly by, reason and at
    when none is given; a note cannot succeed itself, a missing note cannot succeed and a retired note cannot
    succeed."""
    memory, _ = _seeded(
        [
            {"occupant": "o", "text": "a", "at": 0, "maturity": "note"},
            {"occupant": "o", "text": "b", "at": 0, "maturity": "note"},
            {"occupant": "o", "text": "c", "at": 0, "maturity": "note"},
            {"occupant": "o", "text": "d", "at": 0, "maturity": "note"},
            {"occupant": "o", "text": "e", "at": 0, "maturity": "note"},
            {"occupant": "o", "text": "f", "at": 0, "maturity": "note", "retired": {"by": "x", "reason": "r", "at": 0}},
            {"occupant": "o", "text": "g", "at": 0, "maturity": "note"},
        ]
    )
    with_successor = memory.retire(SEAT, 1, "master", "stale", 9, successor=2)
    without_successor = memory.retire(SEAT, 3, "master", "stale", 9)
    checks = (
        (
            "the record with a successor",
            with_successor.get("retired") == {"by": "master", "reason": "stale", "at": 9, "successor": 2},
        ),
        (
            "the record with no successor",
            without_successor.get("retired") == {"by": "master", "reason": "stale", "at": 9},
        ),
        (
            "the refusal of a note as its own successor",
            _refused(lambda: memory.retire(SEAT, 4, "master", "stale", 9, successor=4)),
        ),
        (
            "the refusal of a missing successor",
            _refused(lambda: memory.retire(SEAT, 5, "master", "stale", 9, successor=99)),
        ),
        (
            "the refusal of a retired successor",
            _refused(lambda: memory.retire(SEAT, 7, "master", "stale", 9, successor=6)),
        ),
    )
    return _line("seat memory retire", [what for what, held in checks if not held])


def _store(memory: _Memory) -> Any:
    """A swarm store that holds only this seat memory."""
    return SimpleNamespace(memory=memory)


def _demote_command() -> str:
    """The demote command: it hands its one write on with the seat, number, maturity, who, why and when, and prints
    the seat, the number and the step the memory recorded."""
    memory = _Memory()
    printed = io.StringIO()
    with contextlib.redirect_stdout(printed):
        learned_cli.demote(_store(memory), SEAT, OCCUPANT, DEMOTE_ARGS, 7)
    wrote = memory.writes == [(SEAT, DEMOTE_ARGS.number, DEMOTE_ARGS.maturity, OCCUPANT, DEMOTE_ARGS.reason, 7, {})]
    shown = _parsed(printed.getvalue()) == {"seat": SEAT, "number": DEMOTE_ARGS.number, **DEMOTED}
    checks = (("the one write it hands on", wrote), ("the printed step", shown))
    return _line("demote command", [what for what, held in checks if not held])


def _retire_command() -> str:
    """The retire command: it hands the successor on when given and prints it, and prints none when none is
    given."""
    memory = _Memory()
    printed = io.StringIO()
    with contextlib.redirect_stdout(printed):
        learned_cli.retire(_store(memory), SEAT, OCCUPANT, RETIRE_ARGS, 3)
    handed = memory.writes == [
        (SEAT, RETIRE_ARGS.number, OCCUPANT, RETIRE_ARGS.reason, 3, {"successor": RETIRE_ARGS.successor})
    ]
    shown = _parsed(printed.getvalue()) == {
        "seat": SEAT,
        "number": RETIRE_ARGS.number,
        "retired": True,
        "successor": RETIRE_ARGS.successor,
    }
    bare_printed = io.StringIO()
    with contextlib.redirect_stdout(bare_printed):
        learned_cli.retire(_store(_Memory()), SEAT, OCCUPANT, RETIRE_ARGS_BARE, 3)
    omitted = "successor" not in (_parsed(bare_printed.getvalue()) or {})
    checks = (("the successor handed on", handed), ("the printed successor", shown), ("the omitted successor", omitted))
    return _line("retire command", [what for what, held in checks if not held])


def _retired_listing() -> str:
    """The retired listing: seven tab separated columns naming who retired each note, why and its successor, empty
    for a note that names none."""
    printed = io.StringIO()
    try:
        with contextlib.redirect_stdout(printed):
            learned_cli.listing(NOTES_RETIRED, 0, retired=True)
    except SwarmError:
        pass
    found = printed.getvalue().splitlines()
    checks = (
        ("the row with its successor", ROW_WITH_SUCCESSOR in found),
        ("the row with no successor", ROW_WITHOUT_SUCCESSOR in found),
    )
    return _line("retired listing", [what for what, held in checks if not held])


def _supersession_record() -> str:
    """NoteSource.remove: superseding a note writes the incoming note's number beside its reason in the retired
    record."""
    memory, key = _seeded(
        [
            {"occupant": "eng", "text": "old lesson", "at": 10, "maturity": "note"},
            {"occupant": "later", "text": "new lesson", "at": 20, "maturity": "note"},
        ]
    )
    source = swarm_sources.NoteSource(memory, SEAT, 2)
    removed = source.remove(source.namespace, Instruction("1", "old lesson"))
    retired = json.loads(memory.redis.lindex(key, 0) or "{}").get("retired", {})
    checks = (
        ("the superseded note removed", removed is True),
        (
            "the successor beside the reason",
            retired.get("successor") == 2 and retired.get("reason") == "superseded by learned note 2",
        ),
    )
    return _line("supersession record", [what for what, held in checks if not held])


def lines() -> list[str]:
    """One line per part of the feature, failing where the part lacks what it must hold."""
    return [
        _demote_part(),
        _retire_part(),
        _demote_command(),
        _retire_command(),
        _retired_listing(),
        _supersession_record(),
    ]


def main() -> int:
    found = lines()
    for line in found:
        print(line)
    return int(any(line.startswith("FAIL: ") for line in found))


if __name__ == "__main__":
    sys.exit(main())
