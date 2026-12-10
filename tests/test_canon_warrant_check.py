"""The live check of the canon warrant feature over the shipped build and over builds that drop one part of it."""

import argparse
import runpy
from typing import Any

import pytest

from scripts.feature_checks import canon_warrant as check
from scripts.inbox import warrant
from scripts.seat_brief import sources
from scripts.swarm import learned_cli, prompt

pytestmark = pytest.mark.unit

PARTS = ("warrant refusal", "learned command", "promote command", "seat_notes renderer", "learned_lines renderer")
HELD = [f"the {part} holds the canon warrant" for part in PARTS]
NO_WARRANT = "the refusal of canon with no warrant"
BELOW_CANON = "the refusal of a warrant below canon"
CLEANED = "the cleaned warrant on the write"
AFTER_TEXT = "the warrant after the canon text"


def _lines(capsys: pytest.CaptureFixture[str]) -> list[str]:
    return capsys.readouterr().out.splitlines()


def _failing(failed: dict[int, str]) -> list[str]:
    return [f"FAIL: the {part} lacks {failed[at]}" if at in failed else HELD[at] for at, part in enumerate(PARTS)]


def _bare(line: str) -> str:
    return line.split(" Warrant: ")[0]


@pytest.mark.feature("canon-warrant")
def test_the_shipped_build_holds_every_part(capsys: pytest.CaptureFixture[str]) -> None:
    assert check.main() == 0
    assert _lines(capsys) == HELD


@pytest.mark.feature("canon-warrant")
def test_a_refusal_that_lets_bare_canon_through_fails_the_refusal_and_both_commands(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    real = warrant.refusal

    def refusal(maturity: str, held: str) -> str:
        return "" if maturity == warrant.CANON else real(maturity, held)

    monkeypatch.setattr(warrant, "refusal", refusal)

    assert check.main() == 1
    assert _lines(capsys) == _failing({0: NO_WARRANT, 1: NO_WARRANT, 2: NO_WARRANT})


@pytest.mark.feature("canon-warrant")
def test_a_refusal_that_lets_a_warrant_below_canon_through_fails_by_name(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    real = warrant.refusal

    def refusal(maturity: str, held: str) -> str:
        return real(maturity, held) if maturity == warrant.CANON else ""

    monkeypatch.setattr(warrant, "refusal", refusal)

    assert check.main() == 1
    assert _lines(capsys) == _failing({0: BELOW_CANON})


@pytest.mark.feature("canon-warrant")
def test_a_refusal_that_turns_down_warranted_canon_fails_the_refusal_and_both_commands(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(warrant, "refusal", lambda maturity, held: warrant.NEEDED)

    assert check.main() == 1
    assert _lines(capsys) == _failing({0: f"{NO_WARRANT} and {BELOW_CANON}", 1: CLEANED, 2: CLEANED})


@pytest.mark.feature("canon-warrant")
def test_a_clean_that_keeps_the_spacing_fails_both_commands(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(warrant, "clean", lambda held: held)

    assert check.main() == 1
    assert _lines(capsys) == _failing({1: CLEANED, 2: CLEANED})


@pytest.mark.feature("canon-warrant")
@pytest.mark.parametrize("command,at", [("learn", 1), ("promote", 2)])
def test_a_command_that_writes_without_the_warrant_fails_by_name(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], command: str, at: int
) -> None:
    def write(store: Any, seat: str, by: str, args: argparse.Namespace, moment: int) -> None:
        getattr(store.memory, command)()

    monkeypatch.setattr(learned_cli, command, write)

    assert check.main() == 1
    assert _lines(capsys) == _failing({at: f"{NO_WARRANT} and {CLEANED}"})


@pytest.mark.feature("canon-warrant")
def test_a_seat_brief_renderer_that_drops_the_warrant_fails_by_name(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    real = sources.seat_notes

    def seat_notes(notes: list[dict[str, Any]], seat: str, now: int) -> sources.Learned:
        learned = real(notes, seat, now)
        return sources.Learned(canon=tuple(_bare(line) for line in learned.canon), own=learned.own, data=learned.data)

    monkeypatch.setattr(sources, "seat_notes", seat_notes)

    assert check.main() == 1
    assert _lines(capsys) == _failing({3: AFTER_TEXT})


@pytest.mark.feature("canon-warrant")
def test_a_priming_renderer_that_drops_the_warrant_fails_by_name(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    real = prompt.learned_lines

    def learned_lines(learned: list[dict[str, Any]], now: int | None = None) -> list[str]:
        return [_bare(line) for line in real(learned, now)]

    monkeypatch.setattr(prompt, "learned_lines", learned_lines)

    assert check.main() == 1
    assert _lines(capsys) == _failing({4: AFTER_TEXT})


@pytest.mark.feature("canon-warrant")
@pytest.mark.parametrize("dropped", [False, True], ids=["shipped", "warrant dropped"])
def test_run_as_a_program_the_check_exits_with_its_status(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], dropped: bool
) -> None:
    if dropped:
        monkeypatch.setattr(warrant, "shown", lambda note: note["text"])

    with pytest.raises(SystemExit) as stopped:
        runpy.run_path(str(check.__file__), run_name="__main__")

    assert stopped.value.code == int(dropped)
    assert _lines(capsys) == (_failing({3: AFTER_TEXT, 4: AFTER_TEXT}) if dropped else HELD)
