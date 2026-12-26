"""The fresh session check of a held draft answers no once a push wakes its agent every time or never again."""

import pytest

from scripts.feature_checks import held_draft_wake
from scripts.swarm import fresh_proof, pr_wait

pytestmark = pytest.mark.unit


@pytest.mark.feature("swarm-push-wait")
def test_the_registered_check_passes_on_the_waits_pass_as_it_is() -> None:
    assert fresh_proof.CHECKS["held-draft-wakes-once"] is held_draft_wake.once
    assert held_draft_wake.once() is True


@pytest.mark.feature("swarm-push-wait")
@pytest.mark.parametrize("answer", [False, True])
def test_the_check_fails_once_every_push_wakes_or_none_does(monkeypatch: pytest.MonkeyPatch, answer: bool) -> None:
    def unchanged(*_: object) -> bool:
        return answer

    monkeypatch.setattr(pr_wait, "unchanged", unchanged)
    assert held_draft_wake.once() is False
