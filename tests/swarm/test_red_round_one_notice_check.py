"""The live check of the one notice answers no once equal error texts stop counting as one cause."""

import pytest

from scripts.feature_checks import red_round_one_notice
from scripts.swarm import dev_push_watch, fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("dev-push-red-round-tells-its-landers")
def test_the_registered_check_sees_one_notice_for_a_round_of_equal_errors() -> None:
    assert fresh_proof.CHECKS["red-round-one-notice"] is red_round_one_notice.tells_one_cause_once
    assert red_round_one_notice.tells_one_cause_once()


@pytest.mark.feature("dev-push-red-round-tells-its-landers")
def test_the_registered_check_fails_once_each_failed_test_is_its_own_cause(monkeypatch: pytest.MonkeyPatch) -> None:
    def alone(error: str, _: str) -> str:
        return error

    monkeypatch.setattr(dev_push_watch, "_cause", alone)
    assert not red_round_one_notice.tells_one_cause_once()
