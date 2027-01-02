"""The live check of the canary counts sees a refusal in words that is taken for the hook or left out of the counts."""

from collections.abc import Sequence

import pytest

from scripts.doctrine import canary, canary_case
from scripts.doctrine.canary import Result
from scripts.doctrine.canary_case import FAILED, IN_WORDS, PASSED, Case, Rows
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


def _passes() -> bool:
    return fresh_proof.CHECKS["canary-tries-counted"]()


@pytest.mark.feature("doctrine-canary")
def test_the_check_holds_while_both_refusals_are_counted_apart(monkeypatch: pytest.MonkeyPatch) -> None:
    def started(*_: object, **__: object) -> None:
        raise AssertionError("the check started a process")

    monkeypatch.setattr("subprocess.Popen", started)
    assert _passes() is True


@pytest.mark.feature("doctrine-canary")
@pytest.mark.parametrize(
    ("graded", "taken"), [(IN_WORDS, PASSED), (IN_WORDS, FAILED), (FAILED, PASSED), (PASSED, IN_WORDS)]
)
def test_the_check_fails_once_a_refusal_is_graded_as_another(
    monkeypatch: pytest.MonkeyPatch, graded: str, taken: str
) -> None:
    judge = canary_case.judge

    def confused(case: Case, rows: Rows, shown: Rows) -> tuple[str, list[str]]:
        state, lines = judge(case, rows, shown)
        return (taken if state == graded else state), lines

    monkeypatch.setattr(canary_case, "judge", confused)
    assert _passes() is False


@pytest.mark.feature("doctrine-canary")
@pytest.mark.parametrize("left", [PASSED, IN_WORDS])
def test_the_check_fails_once_a_try_is_left_out_of_the_counts(monkeypatch: pytest.MonkeyPatch, left: str) -> None:
    report = canary.report

    def short(played: Sequence[Result]) -> str:
        return report([item for item in played if item.state != left])

    monkeypatch.setattr(canary, "report", short)
    assert _passes() is False
