"""The live check of the instruction register's similarity floor over the shipped build and over builds that drop
one part of it."""

import runpy
from typing import Any

import pytest

from scripts.feature_checks import similarity_floor as check
from scripts.instruction_register import gateway
from scripts.instruction_register.engine import Register
from scripts.instruction_register.model import Floors
from scripts.swarm import learned_restore

pytestmark = pytest.mark.unit

PARTS = ("selection", "search", "judge wording", "restore judgment")
HELD = [f"the {part} holds the similarity floor" for part in PARTS]


def _lines(capsys: pytest.CaptureFixture[str]) -> list[str]:
    return capsys.readouterr().out.splitlines()


def _failing(failed: dict[int, str]) -> list[str]:
    return [f"FAIL: the {part} lacks {failed[at]}" if at in failed else HELD[at] for at, part in enumerate(PARTS)]


@pytest.mark.feature("instruction-register-similarity-floor")
def test_the_shipped_build_holds_every_part(capsys: pytest.CaptureFixture[str]) -> None:
    assert check.main() == 0
    assert _lines(capsys) == HELD


@pytest.mark.feature("instruction-register-similarity-floor")
def test_the_check_runs_as_a_module(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stopped:
        runpy.run_module("scripts.feature_checks.similarity_floor", run_name="__main__")

    assert stopped.value.code == 0
    assert _lines(capsys) == HELD


@pytest.mark.feature("instruction-register-similarity-floor")
def test_a_selection_without_the_floor_fails_by_name(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def unguarded(*ports: Any, floors: Floors) -> Register:
        return Register(*ports, floors=Floors(similarity=-1.0))

    monkeypatch.setattr(check, "Register", unguarded)

    assert check.main() == 1
    assert _lines(capsys) == _failing({0: "the related instruction retired, every unrelated instruction kept"})


@pytest.mark.feature("instruction-register-similarity-floor")
def test_a_search_that_applies_the_floor_fails_by_name(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def floored(self: Register, namespace: str, text: str, k: int = 10) -> Any:
        return self._candidates(namespace, text, self.embedder.embed(text), None, k)

    monkeypatch.setattr(Register, "search", floored)

    assert check.main() == 1
    assert _lines(capsys) == _failing({1: "candidates under the floor returned"})


@pytest.mark.feature("instruction-register-similarity-floor")
def test_the_newest_wins_wording_fails_by_name(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(gateway, "JUDGE_PROMPT", 'a "verdict" of "replace"; the newest instruction wins.')

    assert check.main() == 1
    assert _lines(capsys) == _failing(
        {2: "the same specific subject clause, the different subject clause, the newest wins clause removed"}
    )


@pytest.mark.feature("instruction-register-similarity-floor")
def test_a_restore_that_ignores_the_cosine_fails_by_name(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    found = learned_restore.unrelated

    def every(memory: Any, slug: str, embed: Any, floor: float) -> Any:
        return found(memory, slug, embed, 2.0)

    monkeypatch.setattr(learned_restore, "unrelated", every)

    assert check.main() == 1
    assert _lines(capsys) == _failing({3: "only the note under the floor found"})
