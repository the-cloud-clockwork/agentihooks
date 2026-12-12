"""The live check of the canon warrant feature over the shipped build and over builds that drop one part of it."""

import argparse
import contextlib
import io
import runpy
from typing import Any

import pytest

from scripts.feature_checks import canon_warrant as check
from scripts.inbox import warrant
from scripts.swarm import learned_cli

pytestmark = pytest.mark.unit

PARTS = ("warrant refusal", "learned command", "promote command")
HELD = [f"the {part} holds the canon warrant" for part in PARTS]
NO_WARRANT = "the refusal of canon with no warrant"
BELOW_CANON = "the refusal of a warrant below canon"
CLEANED = "the cleaned warrant on the write"
PRINTED = "the cleaned warrant in what it printed"
UNCLEAN = f"{CLEANED} and {PRINTED}"


def _lines(capsys: pytest.CaptureFixture[str]) -> list[str]:
    return capsys.readouterr().out.splitlines()


def _failing(failed: dict[int, str]) -> list[str]:
    return [f"FAIL: the {part} lacks {failed[at]}" if at in failed else HELD[at] for at, part in enumerate(PARTS)]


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
    assert _lines(capsys) == _failing({0: f"{NO_WARRANT} and {BELOW_CANON}", 1: UNCLEAN, 2: UNCLEAN})


@pytest.mark.feature("canon-warrant")
def test_a_clean_that_keeps_the_spacing_fails_both_commands(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(warrant, "clean", lambda held: held)

    assert check.main() == 1
    assert _lines(capsys) == _failing({1: UNCLEAN, 2: UNCLEAN})


@pytest.mark.feature("canon-warrant")
@pytest.mark.parametrize("command,at", [("learn", 1), ("promote", 2)])
def test_a_command_that_writes_without_the_warrant_fails_by_name(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], command: str, at: int
) -> None:
    def write(store: Any, seat: str, by: str, args: argparse.Namespace, *rest: Any) -> None:
        getattr(store.memory, command)()

    monkeypatch.setattr(learned_cli, command, write)

    assert check.main() == 1
    assert _lines(capsys) == _failing({at: f"{NO_WARRANT} and {UNCLEAN}"})


@pytest.mark.feature("canon-warrant")
@pytest.mark.parametrize("command,at", [("learn", 1), ("promote", 2)])
def test_a_command_that_writes_before_it_refuses_fails_by_name(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], command: str, at: int
) -> None:
    real = getattr(learned_cli, command)

    def write(store: Any, seat: str, by: str, args: argparse.Namespace, *rest: Any) -> None:
        if not args.warrant:
            getattr(store.memory, command)(warrant=args.warrant)
        real(store, seat, by, args, *rest)

    monkeypatch.setattr(learned_cli, command, write)

    assert check.main() == 1
    assert _lines(capsys) == _failing({at: NO_WARRANT})


@pytest.mark.feature("canon-warrant")
@pytest.mark.parametrize("command,at", [("learn", 1), ("promote", 2)])
@pytest.mark.parametrize("said", ["", "done", "[]"], ids=["nothing", "plain words", "a list"])
def test_a_command_that_prints_no_warrant_fails_by_name(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], command: str, at: int, said: str
) -> None:
    real = getattr(learned_cli, command)

    def write(store: Any, *given: Any) -> None:
        with contextlib.redirect_stdout(io.StringIO()):
            real(store, *given)
        print(said, end="")

    monkeypatch.setattr(learned_cli, command, write)

    assert check.main() == 1
    assert _lines(capsys) == _failing({at: PRINTED})


@pytest.mark.feature("canon-warrant")
@pytest.mark.parametrize("command,at", [("learn", 1), ("promote", 2)])
@pytest.mark.parametrize("field,other", [(0, "engineer@sw"), (1, "engineer"), (3, 1)], ids=["seat", "occupant", "time"])
def test_a_command_that_writes_another_seat_occupant_or_time_fails_by_name(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    command: str,
    at: int,
    field: int,
    other: Any,
) -> None:
    real = getattr(learned_cli, command)

    def write(store: Any, *given: Any) -> None:
        real(store, *given[:field], other, *given[field + 1 :])

    monkeypatch.setattr(learned_cli, command, write)

    assert check.main() == 1
    assert _lines(capsys) == _failing({at: CLEANED})


@pytest.mark.feature("canon-warrant")
@pytest.mark.parametrize("spaced", [False, True], ids=["shipped", "spacing kept"])
def test_run_as_a_program_the_check_exits_with_its_status(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], spaced: bool
) -> None:
    if spaced:
        monkeypatch.setattr(warrant, "clean", lambda held: held)

    with pytest.raises(SystemExit) as stopped:
        runpy.run_path(str(check.__file__), run_name="__main__")

    assert stopped.value.code == int(spaced)
    assert _lines(capsys) == (_failing({1: UNCLEAN, 2: UNCLEAN}) if spaced else HELD)
