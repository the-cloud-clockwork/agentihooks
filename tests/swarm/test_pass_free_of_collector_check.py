"""The registered fresh session check that a finished pass never waits for the telemetry collector."""

import pytest

from scripts.feature_checks import pass_free_of_collector
from scripts.swarm import fresh_proof
from scripts.tick import metrics

pytestmark = pytest.mark.unit
CHECK = "pass-free-of-collector"


@pytest.mark.wall_clock
@pytest.mark.feature("swarm-controller-pass-telemetry")
@pytest.mark.parametrize("fault", ["", "waits", "no flush"])
def test_the_registered_check_fails_once_a_pass_waits_or_sends_nothing(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    if fault == "waits":
        monkeypatch.setattr(metrics.otel, "flush_soon", metrics.otel._flush_pending)
    if fault == "no flush":
        monkeypatch.setattr(metrics.otel, "flush_soon", lambda: None)
    assert fresh_proof.CHECKS[CHECK] is pass_free_of_collector.free
    assert fresh_proof._observe(CHECK) is not bool(fault)
