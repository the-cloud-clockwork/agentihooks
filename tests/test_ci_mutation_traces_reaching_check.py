"""The fresh session check of the mutation planner's narrow selection fails once the planner loses it."""

from collections.abc import Callable

import pytest

from scripts.ci_mutation import plan
from scripts.feature_checks import mutation_traces_reaching
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("mutation-plan-narrows-past-shared-inputs")
def test_the_live_check_is_registered_and_passes() -> None:
    assert fresh_proof.CHECKS["mutation-traces-reaching-tests"] is mutation_traces_reaching.picked
    assert mutation_traces_reaching.picked()


@pytest.mark.feature("mutation-plan-narrows-past-shared-inputs")
@pytest.mark.parametrize(
    "name,answer",
    [("record_drift", lambda *_: None), ("narrow", lambda *_: []), ("select_tests", lambda *_: [])],
    ids=["never-narrows", "narrows-to-nothing", "finds-no-test"],
)
def test_the_live_check_fails_once_the_planner_picks_too_much_or_too_little(
    monkeypatch: pytest.MonkeyPatch, name: str, answer: Callable[..., object]
) -> None:
    monkeypatch.setattr(plan, name, answer)
    assert not mutation_traces_reaching.picked()
