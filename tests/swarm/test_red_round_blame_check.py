"""The live check of the red round notice answers no once the notice misses the landing behind a blind green round."""

import pytest

from scripts.feature_checks import red_round_blame
from scripts.swarm import dev_push_watch, fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("dev-push-red-round-tells-its-landers")
def test_the_registered_check_sees_the_landing_of_the_cancelled_round_named_first() -> None:
    assert fresh_proof.CHECKS["red-round-names-cancelled"] is red_round_blame.named_first
    assert red_round_blame.named_first()


@pytest.mark.feature("dev-push-red-round-tells-its-landers")
def test_the_registered_check_fails_once_only_the_newest_green_round_is_asked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(dev_push_watch, "GREENS_A_PASS", 1)
    assert not red_round_blame.named_first()
