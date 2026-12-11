"""The live check of the learned note restore over the shipped build and over builds that drop one part of it."""

import runpy
from typing import Any

import pytest

from scripts.feature_checks import note_restore as check
from scripts.swarm import learned_restore

pytestmark = pytest.mark.unit

PARTS = ("restore judgment", "restore at the cap")
HELD = [f"the {part} holds" for part in PARTS]


def _lines(capsys: pytest.CaptureFixture[str]) -> list[str]:
    return capsys.readouterr().out.splitlines()


def _failing(failed: dict[int, str]) -> list[str]:
    return [f"FAIL: the {part} lacks {failed[at]}" if at in failed else HELD[at] for at, part in enumerate(PARTS)]


@pytest.mark.feature("learned-note-restore")
def test_the_shipped_build_holds_every_part(capsys: pytest.CaptureFixture[str]) -> None:
    assert check.main() == 0
    assert _lines(capsys) == HELD


@pytest.mark.feature("learned-note-restore")
def test_the_check_runs_as_a_module(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stopped:
        runpy.run_module("scripts.feature_checks.note_restore", run_name="__main__")

    assert stopped.value.code == 0
    assert _lines(capsys) == HELD


@pytest.mark.feature("learned-note-restore")
def test_a_restore_that_ignores_the_cosine_fails_by_name(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    found = learned_restore.unrelated

    def every(memory: Any, slug: str, embed: Any, floor: float) -> Any:
        return found(memory, slug, embed, 2.0)

    monkeypatch.setattr(learned_restore, "unrelated", every)

    assert check.main() == 1
    assert _lines(capsys) == _failing({0: "only the notes under the floor found"})


@pytest.mark.feature("learned-note-restore")
def test_a_restore_that_misses_a_superseded_note_fails_by_name(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    found = learned_restore.unrelated

    def blind(memory: Any, slug: str, embed: Any, floor: float) -> Any:
        items, read, unjudged = found(memory, slug, embed, floor)
        return items, read - 1, unjudged

    monkeypatch.setattr(learned_restore, "unrelated", blind)

    assert check.main() == 1
    assert _lines(capsys) == _failing({0: "every superseded note read"})


@pytest.mark.feature("learned-note-restore")
def test_a_restore_that_ignores_the_cap_fails_by_name(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def everything(memory: Any, found: list[Any]) -> tuple[list[Any], list[Any]]:
        return found, []

    monkeypatch.setattr(learned_restore, "split", everything)

    assert check.main() == 1
    assert _lines(capsys) == _failing({1: "the canon and the insight note restored, the plain note left retired"})
