"""The live check of the lost runner answers no once the watch blames landings for a lost runner."""

import pytest

from scripts.feature_checks import lost_runner_round
from scripts.swarm import dev_push_watch, fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("dev-push-lost-runner-blames-nobody")
def test_the_registered_check_sees_the_lost_runner_ask_no_landing() -> None:
    assert fresh_proof.CHECKS["lost-runner-asks-no-landing"] is lost_runner_round.asks_no_landing
    assert lost_runner_round.asks_no_landing()


@pytest.mark.feature("dev-push-lost-runner-blames-nobody")
def test_the_registered_check_fails_once_the_note_of_a_lost_runner_is_not_known(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(dev_push_watch, "LOST_SIGN", "another note")
    assert not lost_runner_round.asks_no_landing()
