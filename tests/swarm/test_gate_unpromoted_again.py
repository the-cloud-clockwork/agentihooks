"""The live check of the restart after a green gate without a promotion fails on a start that reads the run's colour."""

import pytest

from scripts import ci_gate_dispatch
from scripts.feature_checks import gate_unpromoted_again
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("gate-runs-on-dev-one-at-a-time")
def test_the_restart_check_passes_and_is_registered() -> None:
    assert fresh_proof.CHECKS["unpromoted-gate-starts-again"] is gate_unpromoted_again.started_again
    assert gate_unpromoted_again.started_again() is True


@pytest.mark.feature("gate-runs-on-dev-one-at-a-time")
@pytest.mark.parametrize("answer", [True, False], ids=["green-holds-it-back", "promoted-is-graded-twice"])
def test_the_restart_check_fails_on_a_start_that_does_not_ask_for_the_promotion(
    monkeypatch: pytest.MonkeyPatch, answer: bool
) -> None:
    monkeypatch.setattr(ci_gate_dispatch, "promoted", lambda repository, run: answer)
    assert gate_unpromoted_again.started_again() is False
