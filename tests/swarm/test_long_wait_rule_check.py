"""The fresh session check of long waits answers no once the installed rule keeps the place of a long wait."""

from typing import Any

import pytest

from scripts.feature_checks import long_wait_rule
from scripts.swarm import fresh_proof, idle, long_wait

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


@pytest.mark.feature("swarm-long-wait-frees-place")
def test_the_check_fails_when_the_rule_only_logs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(long_wait, "GATE", long_wait.LongWaitGate(default_mode="observe"))
    assert long_wait_rule.judged() is False


@pytest.mark.feature("swarm-long-wait-frees-place")
def test_the_check_fails_when_a_wait_on_checks_frees_the_place(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(long_wait, "KEPT", ())
    assert long_wait_rule.judged() is False


@pytest.mark.feature("swarm-long-wait-frees-place")
def test_the_check_of_the_reads_passes_on_one_batch() -> None:
    assert fresh_proof.CHECKS["long-waits-read-together"] is long_wait_rule.read_together
    assert long_wait_rule.read_together() is True


@pytest.mark.feature("swarm-long-wait-frees-place")
def test_the_check_of_the_reads_fails_when_each_agent_is_read_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    def alone(redis: Any, slug: str, resolved: idle.Resolved) -> dict[str, dict[str, str]]:
        return {name: {"1": name} for name in resolved if redis.hgetall(name) is not None}

    monkeypatch.setattr(idle, "stored_waits", alone)
    assert long_wait_rule.read_together() is False
