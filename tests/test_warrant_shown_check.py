"""The live check of the shown warrant feature over the shipped build and over builds that drop one part of it."""

import runpy
from collections.abc import Callable
from importlib import import_module
from types import SimpleNamespace
from typing import Any

import pytest

from hooks.context import context_recycle
from scripts.feature_checks import warrant_shown as check
from scripts.inbox import warrant
from scripts.seat_brief import sources
from scripts.swarm import learned_cli, prompt
from scripts.swarm.store import SwarmError

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]

PARTS = ("seat_notes renderer", "learned_lines renderer", "seat_text renderer", "learned listing", "hard gate")
HELD = [f"the {part} holds the shown warrant" for part in PARTS]
WARRANT, PLAIN = "the canon note's warrant after its text", "the plain note's unchanged line"
SIX, EMPTY = "the canon note's six columns", "the plain note's empty warrant column"
WHOLE = "an end with no refusal"
PASSES, STOPS = "the canon note with its warrant", "the refusal of a warrant with no maturity"
Row = Callable[[dict[str, Any], int], str]


def _lines(capsys: pytest.CaptureFixture[str]) -> list[str]:
    return capsys.readouterr().out.splitlines()


def _failing(failed: dict[int, str]) -> list[str]:
    return [f"FAIL: the {part} lacks {failed[at]}" if at in failed else HELD[at] for at, part in enumerate(PARTS)]


def _four_columns(real: Row, note: dict[str, Any], now: int) -> str:
    return f"{note['seat']}\t{note['number']}\t{note['maturity']}\t{note['text']}"


def _no_warrant(real: Row, note: dict[str, Any], now: int) -> str:
    return real({key: held for key, held in note.items() if key != "warrant"}, now)


def _no_empty_column(real: Row, note: dict[str, Any], now: int) -> str:
    return real(note, now).rstrip("\t")


@pytest.mark.feature("warrant-shown")
def test_the_shipped_build_holds_every_part(capsys: pytest.CaptureFixture[str]) -> None:
    assert check.main() == 0
    assert _lines(capsys) == HELD


@pytest.mark.feature("warrant-shown")
def test_a_shown_that_drops_the_warrant_fails_the_three_renderers_by_name(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(warrant, "shown", lambda note: note["text"])

    assert check.main() == 1
    assert _lines(capsys) == _failing({0: WARRANT, 1: WARRANT, 2: WARRANT})


@pytest.mark.feature("warrant-shown")
def test_a_shown_that_marks_a_note_with_no_warrant_fails_the_three_renderers_by_name(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(warrant, "shown", lambda note: f"{note['text']} (warrant: {note.get('warrant', '')})")

    assert check.main() == 1
    assert _lines(capsys) == _failing({0: PLAIN, 1: PLAIN, 2: PLAIN})


@pytest.mark.feature("warrant-shown")
@pytest.mark.parametrize(
    "renderer,failed",
    [(sources, {0: WARRANT}), (prompt, {1: WARRANT, 2: WARRANT})],
    ids=["seat_notes", "learned_lines"],
)
def test_a_renderer_that_prints_the_bare_text_fails_by_name(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], renderer: Any, failed: dict[int, str]
) -> None:
    monkeypatch.setattr(renderer, "warrant", SimpleNamespace(shown=lambda note: note["text"]))

    assert check.main() == 1
    assert _lines(capsys) == _failing(failed)


@pytest.mark.feature("warrant-shown")
def test_a_seat_resource_that_drops_the_warrant_fails_by_name(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    culture = import_module("hooks.mcp.culture")
    real = culture.seat_text
    shown = f" (warrant: {check.WORDS})"
    monkeypatch.setattr(culture, "seat_text", lambda store, slug, seat: real(store, slug, seat).replace(shown, ""))

    assert check.main() == 1
    assert _lines(capsys) == _failing({2: WARRANT})


@pytest.mark.feature("warrant-shown")
@pytest.mark.parametrize(
    "row,what",
    [
        (
            _four_columns,
            f"{SIX} and {EMPTY} and {WHOLE}: {learned_cli.UNLISTED.format(notes='eng-1@sw 1, eng-1@sw 2')}",
        ),
        (_no_warrant, SIX),
        (_no_empty_column, f"{EMPTY} and {WHOLE}: {learned_cli.UNLISTED.format(notes='eng-1@sw 2')}"),
    ],
    ids=["four columns", "warrant dropped", "empty column dropped"],
)
def test_a_listing_row_that_drops_a_column_fails_by_name(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    row: Callable[[Row, dict[str, Any], int], str],
    what: str,
) -> None:
    real = learned_cli.row
    monkeypatch.setattr(learned_cli, "row", lambda note, now: row(real, note, now))

    assert check.main() == 1
    assert _lines(capsys) == _failing({3: what})


@pytest.mark.feature("warrant-shown")
def test_a_listing_that_prints_every_row_and_then_refuses_fails_by_name(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    real = learned_cli.listing

    def late(notes: list[dict[str, Any]], now: int) -> None:
        real(notes, now)
        raise SwarmError("a late refusal")

    monkeypatch.setattr(learned_cli, "listing", late)

    assert check.main() == 1
    assert _lines(capsys) == _failing({3: f"{WHOLE}: a late refusal"})


@pytest.mark.feature("warrant-shown")
@pytest.mark.parametrize(
    "step,what",
    [
        (lambda words: len(words) == 1, PASSES),
        (lambda words: True, STOPS),
        (lambda words: len(words) == 3, f"{PASSES} and {STOPS}"),
    ],
    ids=["warrant refused", "everything allowed", "both wrong"],
)
def test_a_hard_gate_that_misjudges_a_learned_form_fails_by_name(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    step: Callable[[list[str]], bool],
    what: str,
) -> None:
    monkeypatch.setattr(context_recycle, "learned_step", step)

    assert check.main() == 1
    assert _lines(capsys) == _failing({4: what})


@pytest.mark.feature("warrant-shown")
@pytest.mark.parametrize("names", ["NAMES", "COLUMNS", "GATE"])
def test_a_name_with_no_expected_answer_stops_the_check(monkeypatch: pytest.MonkeyPatch, names: str) -> None:
    monkeypatch.setattr(check, names, (*getattr(check, names), "a third part"))

    with pytest.raises(ValueError, match="shorter"):
        check.main()


@pytest.mark.feature("warrant-shown")
@pytest.mark.parametrize("dropped", [False, True], ids=["shipped", "warrant dropped"])
def test_run_as_a_program_the_check_exits_with_its_status(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], dropped: bool
) -> None:
    if dropped:
        monkeypatch.setattr(warrant, "shown", lambda note: note["text"])

    with pytest.raises(SystemExit) as stopped:
        runpy.run_path(str(check.__file__), run_name="__main__")

    assert stopped.value.code == int(dropped)
    assert _lines(capsys) == (_failing({0: WARRANT, 1: WARRANT, 2: WARRANT}) if dropped else HELD)
