"""The live check of the loud demotion feature over the shipped build and over builds that drop one part of it."""

import argparse
import json
import runpy
from collections.abc import Callable
from typing import Any

import pytest

from scripts.feature_checks import loud_demotion as check
from scripts.inbox import seats
from scripts.instruction_register import swarm_sources
from scripts.instruction_register.model import Instruction
from scripts.swarm import learned_cli

pytestmark = pytest.mark.unit

PARTS = (
    "seat memory demote",
    "seat memory retire",
    "demote command",
    "retire command",
    "retired listing",
    "supersession record",
)
HELD = [f"the {part} holds loud demotion" for part in PARTS]


def _lines(capsys: pytest.CaptureFixture[str]) -> list[str]:
    return capsys.readouterr().out.splitlines()


def _failing(failed: dict[int, str]) -> list[str]:
    return [f"FAIL: the {part} lacks {failed[at]}" if at in failed else HELD[at] for at, part in enumerate(PARTS)]


@pytest.mark.feature("loud-demotion")
def test_the_shipped_build_holds_every_part(capsys: pytest.CaptureFixture[str]) -> None:
    assert check.main() == 0
    assert _lines(capsys) == HELD


@pytest.mark.feature("loud-demotion")
def test_a_demote_that_keeps_the_warrant_fails_by_name(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    real = seats.SeatMemory.demote

    def demote(
        self: seats.SeatMemory, address: str, number: int, maturity: str, by: str, reason: str, at: int
    ) -> dict[str, Any]:
        entry = real(self, address, number, maturity, by, reason, at)
        entry["warrant"] = "kept anyway"
        return entry

    monkeypatch.setattr(seats.SeatMemory, "demote", demote)

    assert check.main() == 1
    assert _lines(capsys) == _failing({0: "the dropped warrant"})


@pytest.mark.feature("loud-demotion")
def test_a_demote_that_records_no_step_fails_by_name(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    real = seats.SeatMemory.demote

    def demote(
        self: seats.SeatMemory, address: str, number: int, maturity: str, by: str, reason: str, at: int
    ) -> dict[str, Any]:
        entry = real(self, address, number, maturity, by, reason, at)
        entry.pop("demotions", None)
        return entry

    monkeypatch.setattr(seats.SeatMemory, "demote", demote)

    assert check.main() == 1
    assert _lines(capsys) == _failing({0: "the recorded step and the lost warrant on the step"})


@pytest.mark.feature("loud-demotion")
def test_a_demote_that_lowers_a_retired_note_fails_by_name(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def demote(
        self: seats.SeatMemory, address: str, number: int, maturity: str, by: str, reason: str, at: int
    ) -> dict[str, Any]:
        def lowered(entry: dict[str, Any], _: list[dict[str, Any]]) -> dict[str, Any]:
            held = entry["maturity"]
            if seats.MATURITIES.index(maturity) >= seats.MATURITIES.index(held):
                raise seats.SeatError(f"learned note {number} is {held}; demote only lowers it")
            if not reason.strip():
                raise seats.SeatError("a demotion needs a reason")
            step = {"from": held, "to": maturity, "by": by, "reason": reason, "at": at}
            if "warrant" in entry:
                step["warrant"] = entry["warrant"]
            kept = {name: value for name, value in entry.items() if name != "warrant"}
            return {**kept, "maturity": maturity, "demotions": [*entry.get("demotions", []), step]}

        return self._rewrite(address, number, lowered)

    monkeypatch.setattr(seats.SeatMemory, "demote", demote)

    assert check.main() == 1
    assert _lines(capsys) == _failing({0: "the refusal of a retired note"})


@pytest.mark.feature("loud-demotion")
def test_a_retire_that_drops_the_successor_fails_by_name(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    real = seats.SeatMemory.retire

    def retire(
        self: seats.SeatMemory,
        address: str,
        number: int,
        by: str,
        reason: str,
        at: int,
        successor: int | None = None,
    ) -> dict[str, Any]:
        entry = real(self, address, number, by, reason, at, successor=successor)
        entry.get("retired", {}).pop("successor", None)
        return entry

    monkeypatch.setattr(seats.SeatMemory, "retire", retire)

    assert check.main() == 1
    assert _lines(capsys) == _failing({1: "the record with a successor"})


@pytest.mark.feature("loud-demotion")
def test_a_retire_that_accepts_itself_as_successor_fails_by_name(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    real = seats.SeatMemory.retire

    def retire(
        self: seats.SeatMemory,
        address: str,
        number: int,
        by: str,
        reason: str,
        at: int,
        successor: int | None = None,
    ) -> dict[str, Any]:
        successor = None if successor == number else successor
        return real(self, address, number, by, reason, at, successor=successor)

    monkeypatch.setattr(seats.SeatMemory, "retire", retire)

    assert check.main() == 1
    assert _lines(capsys) == _failing({1: "the refusal of a note as its own successor"})


@pytest.mark.feature("loud-demotion")
def test_a_demote_command_that_prints_nothing_fails_by_name(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def demote(store: Any, seat: str, by: str, args: argparse.Namespace, at: int) -> None:
        store.memory.demote(seat, args.number, args.maturity, by, args.reason, at)

    monkeypatch.setattr(learned_cli, "demote", demote)

    assert check.main() == 1
    assert _lines(capsys) == _failing({2: "the printed step"})


@pytest.mark.feature("loud-demotion")
def test_a_retire_command_that_writes_twice_fails_by_name(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    real = learned_cli.retire

    def retire(store: Any, seat: str, by: str, args: argparse.Namespace, at: int) -> None:
        store.memory.retire(seat, args.number, by, args.reason, at, successor=args.successor)
        real(store, seat, by, args, at)

    monkeypatch.setattr(learned_cli, "retire", retire)

    assert check.main() == 1
    assert _lines(capsys) == _failing({3: "the successor handed on"})


@pytest.mark.feature("loud-demotion")
def test_a_retire_command_that_writes_with_another_time_fails_by_name(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    real = learned_cli.retire

    def retire(store: Any, seat: str, by: str, args: argparse.Namespace, at: int) -> None:
        real(store, seat, by, args, at + 1)

    monkeypatch.setattr(learned_cli, "retire", retire)

    assert check.main() == 1
    assert _lines(capsys) == _failing({3: "the successor handed on"})


@pytest.mark.feature("loud-demotion")
def test_a_retired_listing_that_drops_the_successor_column_fails_by_name(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    real = learned_cli.retired_row

    def retired_row(note: dict[str, Any]) -> str:
        seat, number, maturity, by, why, _successor, text = real(note).split("\t")
        return "\t".join((seat, number, maturity, by, why, text))

    monkeypatch.setattr(learned_cli, "retired_row", retired_row)

    assert check.main() == 1
    assert _lines(capsys) == _failing({4: "the row with its successor and the row with no successor"})


@pytest.mark.feature("loud-demotion")
def test_a_supersession_record_with_no_successor_fails_by_name(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    real = swarm_sources.NoteSource.remove

    def remove(self: swarm_sources.NoteSource, namespace: str, instruction: Any) -> bool:
        held = self.number
        object.__setattr__(self, "number", 10**9)
        try:
            return real(self, namespace, instruction)
        finally:
            object.__setattr__(self, "number", held)

    monkeypatch.setattr(swarm_sources.NoteSource, "remove", remove)

    assert check.main() == 1
    assert _lines(capsys) == _failing({5: "the superseded note removed and the successor beside the reason"})


@pytest.mark.feature("loud-demotion")
@pytest.mark.parametrize("broken", [False, True], ids=["shipped", "warrant kept"])
def test_run_as_a_program_the_check_exits_with_its_status(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], broken: bool
) -> None:
    if broken:
        real = seats.SeatMemory.demote

        def demote(
            self: seats.SeatMemory, address: str, number: int, maturity: str, by: str, reason: str, at: int
        ) -> dict[str, Any]:
            entry = real(self, address, number, maturity, by, reason, at)
            entry["warrant"] = "kept anyway"
            return entry

        monkeypatch.setattr(seats.SeatMemory, "demote", demote)

    with pytest.raises(SystemExit) as stopped:
        runpy.run_path(str(check.__file__), run_name="__main__")

    assert stopped.value.code == int(broken)
    assert _lines(capsys) == (_failing({0: "the dropped warrant"}) if broken else HELD)


def _note(text: str, maturity: str = "note", **more: Any) -> dict[str, Any]:
    return {"occupant": "o", "text": text, "at": 0, "maturity": maturity, **more}


def _was_retired() -> dict[str, Any]:
    return {"by": "x", "reason": "r", "at": 0}


SEEDED = [
    [
        _note("a", seats.CANON, warrant=check.WORDS),
        _note("b"),
        _note("c", "insight", retired=_was_retired()),
        _note("d", seats.CANON),
    ],
    [*(_note(text) for text in "abcde"), _note("f", retired=_was_retired()), _note("g")],
    [
        {"occupant": "eng", "text": "old lesson", "at": 10, "maturity": "note"},
        {"occupant": "later", "text": "new lesson", "at": 20, "maturity": "note"},
    ],
]
DEMOTIONS = [
    (check.SEAT, 1, "insight", "master", "stale", 5),
    (check.SEAT, 2, "note", "master", "stale", 5),
    (check.SEAT, 3, "data", "master", "stale", 5),
    (check.SEAT, 4, "insight", "master", "", 5),
]
RETIREMENTS = [
    (check.SEAT, 1, "master", "stale", 9, 2),
    (check.SEAT, 3, "master", "stale", 9, None),
    (check.SEAT, 4, "master", "stale", 9, 4),
    (check.SEAT, 5, "master", "stale", 9, 99),
    (check.SEAT, 7, "master", "stale", 9, 6),
]


@pytest.mark.feature("loud-demotion")
def test_each_part_seeds_exactly_the_notes_it_grades(monkeypatch: pytest.MonkeyPatch) -> None:
    real = check._seeded
    seeded: list[Any] = []

    def recording(notes: list[dict[str, Any]]) -> tuple[seats.SeatMemory, str]:
        seeded.append(json.loads(json.dumps(notes)))
        return real(notes)

    monkeypatch.setattr(check, "_seeded", recording)

    assert check.lines() == HELD
    assert seeded == SEEDED


@pytest.mark.feature("loud-demotion")
def test_the_seat_memory_parts_hand_on_the_fixed_who_why_and_when(monkeypatch: pytest.MonkeyPatch) -> None:
    demote, retire = seats.SeatMemory.demote, seats.SeatMemory.retire
    demotions: list[tuple[Any, ...]] = []
    retirements: list[tuple[Any, ...]] = []

    def demoting(
        self: seats.SeatMemory, address: str, number: int, maturity: str, by: str, reason: str, at: int
    ) -> dict[str, Any]:
        demotions.append((address, number, maturity, by, reason, at))
        return demote(self, address, number, maturity, by, reason, at)

    def retiring(
        self: seats.SeatMemory,
        address: str,
        number: int,
        by: str,
        reason: str,
        at: int,
        successor: int | None = None,
    ) -> dict[str, Any]:
        retirements.append((address, number, by, reason, at, successor))
        return retire(self, address, number, by, reason, at, successor=successor)

    monkeypatch.setattr(seats.SeatMemory, "demote", demoting)
    monkeypatch.setattr(seats.SeatMemory, "retire", retiring)

    assert check.lines() == HELD
    assert demotions == DEMOTIONS
    assert retirements == RETIREMENTS


@pytest.mark.feature("loud-demotion")
def test_each_refusal_is_read_from_the_row_of_the_note_it_names(monkeypatch: pytest.MonkeyPatch) -> None:
    real = check._blocked
    read: list[tuple[Any, ...]] = []

    def recording(memory: seats.SeatMemory, key: str, number: int, index: int, maturity: str, reason: str) -> bool:
        read.append((key, number, index, maturity, reason))
        return real(memory, key, number, index, maturity, reason)

    monkeypatch.setattr(check, "_blocked", recording)
    key = seats.SeatMemory(check._Redis()).key(check.SEAT, "learned")

    assert check.lines() == HELD
    assert read == [(key, 2, 1, "note", "stale"), (key, 3, 2, "data", "stale"), (key, 4, 3, "insight", "")]


@pytest.mark.feature("loud-demotion")
def test_the_commands_the_listing_and_the_supersession_get_the_fixed_arguments(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    retire, listing, remove = learned_cli.retire, learned_cli.listing, swarm_sources.NoteSource.remove
    calls: list[tuple[Any, ...]] = []

    def retiring(store: Any, seat: str, by: str, args: argparse.Namespace, at: int) -> None:
        calls.append(("retire", seat, by, args, at))
        retire(store, seat, by, args, at)

    def listed(notes: list[dict[str, Any]], now: int, retired: bool = False) -> None:
        calls.append(("listing", notes, now, retired))
        listing(notes, now, retired=retired)

    def removing(self: swarm_sources.NoteSource, namespace: str, instruction: Instruction) -> bool:
        calls.append(("remove", namespace, instruction))
        return remove(self, namespace, instruction)

    monkeypatch.setattr(learned_cli, "retire", retiring)
    monkeypatch.setattr(learned_cli, "listing", listed)
    monkeypatch.setattr(swarm_sources.NoteSource, "remove", removing)

    assert check.lines() == HELD
    assert calls == [
        ("retire", check.SEAT, check.OCCUPANT, check.RETIRE_ARGS, 3),
        ("retire", check.SEAT, check.OCCUPANT, check.RETIRE_ARGS_BARE, 3),
        ("listing", check.NOTES_RETIRED, 0, True),
        ("remove", f"swarm:sw:seat:{check.SEAT}", Instruction("1", "old lesson")),
    ]


def _accepting(number: int) -> Callable[..., dict[str, Any]]:
    real = seats.SeatMemory.demote

    def demote(
        self: seats.SeatMemory, address: str, asked: int, maturity: str, by: str, reason: str, at: int
    ) -> dict[str, Any]:
        return {} if asked == number else real(self, address, asked, maturity, by, reason, at)

    return demote


def _another_target() -> Callable[..., dict[str, Any]]:
    real = seats.SeatMemory.demote

    def demote(
        self: seats.SeatMemory, address: str, number: int, maturity: str, by: str, reason: str, at: int
    ) -> dict[str, Any]:
        entry = real(self, address, number, maturity, by, reason, at)
        entry["demotions"][-1]["to"] = seats.CANON
        return entry

    return demote


def _refusing_the_first() -> Callable[..., dict[str, Any]]:
    real = seats.SeatMemory.demote

    def demote(
        self: seats.SeatMemory, address: str, number: int, maturity: str, by: str, reason: str, at: int
    ) -> dict[str, Any]:
        if number == 1:
            raise seats.SeatError("refused")
        return real(self, address, number, maturity, by, reason, at)

    return demote


@pytest.mark.feature("loud-demotion")
@pytest.mark.parametrize(
    "fault,what",
    [
        (lambda: _accepting(2), "the refusal of an equal target"),
        (lambda: _accepting(4), "the refusal of a blank reason"),
        (_another_target, "the recorded step"),
        (_refusing_the_first, "the recorded step and the lost warrant on the step and the dropped warrant"),
    ],
    ids=["equal target accepted", "blank reason accepted", "step to another target", "first demotion refused"],
)
def test_a_demote_fault_fails_alone_by_its_name(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    fault: Callable[[], Callable[..., dict[str, Any]]],
    what: str,
) -> None:
    monkeypatch.setattr(seats.SeatMemory, "demote", fault())

    assert check.main() == 1
    assert _lines(capsys) == _failing({0: what})


def _retiring(change: Callable[[dict[str, Any], int | None], dict[str, Any]], accepted: int | None) -> Any:
    real = seats.SeatMemory.retire

    def retire(
        self: seats.SeatMemory,
        address: str,
        number: int,
        by: str,
        reason: str,
        at: int,
        successor: int | None = None,
    ) -> dict[str, Any]:
        if accepted is not None and successor == accepted:
            return {}
        return change(real(self, address, number, by, reason, at, successor=successor), successor)

    return retire


def _marked_when_bare(entry: dict[str, Any], successor: int | None) -> dict[str, Any]:
    if successor is None:
        entry["retired"]["extra"] = True
    return entry


def _kept(entry: dict[str, Any], successor: int | None) -> dict[str, Any]:
    return entry


@pytest.mark.feature("loud-demotion")
@pytest.mark.parametrize(
    "change,accepted,what",
    [
        (_marked_when_bare, None, "the record with no successor"),
        (_kept, 99, "the refusal of a missing successor"),
        (_kept, 6, "the refusal of a retired successor"),
    ],
    ids=["bare record changed", "missing successor accepted", "retired successor accepted"],
)
def test_a_retire_fault_fails_alone_by_its_name(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    change: Callable[[dict[str, Any], int | None], dict[str, Any]],
    accepted: int | None,
    what: str,
) -> None:
    monkeypatch.setattr(seats.SeatMemory, "retire", _retiring(change, accepted))

    assert check.main() == 1
    assert _lines(capsys) == _failing({1: what})


@pytest.mark.feature("loud-demotion")
def test_a_demote_command_that_writes_twice_fails_by_name(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    real = learned_cli.demote

    def demote(store: Any, seat: str, by: str, args: argparse.Namespace, at: int) -> None:
        store.memory.demote(seat, args.number, args.maturity, by, args.reason, at)
        real(store, seat, by, args, at)

    monkeypatch.setattr(learned_cli, "demote", demote)

    assert check.main() == 1
    assert _lines(capsys) == _failing({2: "the one write it hands on"})


@pytest.mark.feature("loud-demotion")
@pytest.mark.parametrize(
    "always,what",
    [(False, "the printed successor"), (True, "the omitted successor")],
    ids=["successor never printed", "successor always printed"],
)
def test_a_retire_command_that_prints_the_successor_wrongly_fails_by_name(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], always: bool, what: str
) -> None:
    def retire(store: Any, seat: str, by: str, args: argparse.Namespace, at: int) -> None:
        store.memory.retire(seat, args.number, by, args.reason, at, successor=args.successor)
        shown = {"successor": args.successor} if always else {}
        print(json.dumps({"seat": seat, "number": args.number, "retired": True} | shown))

    monkeypatch.setattr(learned_cli, "retire", retire)

    assert check.main() == 1
    assert _lines(capsys) == _failing({3: what})


def _another_reason(rows: list[str]) -> list[str]:
    note = json.loads(rows[0])
    note["retired"]["reason"] = "another reason"
    return [json.dumps(note), *rows[1:]]


def _no_rows(rows: list[str]) -> list[str]:
    return []


@pytest.mark.feature("loud-demotion")
@pytest.mark.parametrize("left", [_another_reason, _no_rows], ids=["another reason", "no rows left"])
def test_a_supersession_record_without_its_reason_fails_alone_by_name(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], left: Callable[[list[str]], list[str]]
) -> None:
    real = swarm_sources.NoteSource.remove

    def remove(self: swarm_sources.NoteSource, namespace: str, instruction: Instruction) -> bool:
        removed = real(self, namespace, instruction)
        redis: Any = self.memory.redis
        key = self.memory.key(self.address, "learned")
        redis.lists[key] = left(redis.lists[key])
        return removed

    monkeypatch.setattr(swarm_sources.NoteSource, "remove", remove)

    assert check.main() == 1
    assert _lines(capsys) == _failing({5: "the successor beside the reason"})


@pytest.mark.feature("loud-demotion")
def test_the_fake_redis_reads_a_list_the_way_redis_does() -> None:
    redis = check._Redis()
    redis.lists["held"] = ["a", "b", "c"]

    assert redis.lrange("missing", 0, -1) == []
    assert redis.lrange("held", 0, 1) == ["a", "b"]
    assert redis.lrange("held", 1, -1) == ["b", "c"]
    assert redis.lindex("held", -3) == "a"
    assert redis.lindex("held", 3) is None
    assert redis.lindex("missing", 0) is None
    assert check._Pipe(redis).lrange("held", 1, -1) == ["b", "c"]


@pytest.mark.feature("loud-demotion")
def test_the_fake_memory_answers_a_demotion_with_what_the_seat_memory_answers() -> None:
    memory, _ = check._seeded([_note("a", seats.CANON, warrant=check.WORDS)])
    real = memory.demote(check.SEAT, 1, "insight", check.OCCUPANT, "stale", 7)

    assert check._Memory().demote() == {"maturity": real["maturity"], "demotions": real["demotions"]}
