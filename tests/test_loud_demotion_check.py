"""The live check of the loud demotion feature over the shipped build and over builds that drop one part of it."""

import argparse
import runpy
from typing import Any

import pytest

from scripts.feature_checks import loud_demotion as check
from scripts.inbox import seats
from scripts.instruction_register import swarm_sources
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
