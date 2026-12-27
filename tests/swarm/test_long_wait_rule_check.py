"""The fresh session check of long waits answers no once the installed rule keeps the place of a long wait."""

import pytest

from scripts.feature_checks import long_wait_rule
from scripts.swarm import fresh_proof, long_wait

pytestmark = pytest.mark.unit


@pytest.mark.feature("swarm-long-wait-frees-place")
def test_the_registered_check_passes_on_the_rule() -> None:
    assert fresh_proof.CHECKS["long-wait-judged"] is long_wait_rule.judged
    assert long_wait_rule.judged() is True


@pytest.mark.feature("swarm-long-wait-frees-place")
def test_the_check_fails_when_a_long_wait_keeps_its_place(monkeypatch: pytest.MonkeyPatch) -> None:
    def kept(*_: object) -> str:
        return ""

    monkeypatch.setattr(long_wait, "why", kept)
    assert long_wait_rule.judged() is False
