"""The live check of the dropped round answers no once the watch starts none."""

import pytest

from scripts.feature_checks import dropped_round_verdict
from scripts.swarm import dev_push_watch, fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("dev-push-dropped-round-gets-verdict")
def test_the_registered_check_sees_the_dropped_round_start_once() -> None:
    assert fresh_proof.CHECKS["dropped-round-gets-verdict"] is dropped_round_verdict.starts_once
    assert dropped_round_verdict.starts_once()


@pytest.mark.feature("dev-push-dropped-round-gets-verdict")
def test_the_registered_check_fails_once_a_dropped_round_is_not_known(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dev_push_watch, "NEVER_RAN", "another end")
    assert not dropped_round_verdict.starts_once()
