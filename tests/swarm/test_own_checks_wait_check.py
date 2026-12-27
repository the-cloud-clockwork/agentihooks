"""The fresh session check of a named checks wait answers no once a push swaps it for the pull request of the task."""

import pytest

from scripts.feature_checks import own_checks_wait
from scripts.swarm import fresh_proof, pr_wait

pytestmark = pytest.mark.unit


@pytest.mark.feature("swarm-push-wait")
def test_the_registered_check_passes_while_the_named_wait_is_kept() -> None:
    assert fresh_proof.CHECKS["own-checks-wait-kept"] is own_checks_wait.kept
    assert own_checks_wait.kept() is True


@pytest.mark.feature("swarm-push-wait")
def test_the_check_fails_once_a_push_swaps_the_named_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    def swapped(*_: object) -> bool:
        return False

    monkeypatch.setattr(pr_wait, "holds_own_checks", swapped)
    assert own_checks_wait.kept() is False
