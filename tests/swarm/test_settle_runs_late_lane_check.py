import pytest

from scripts.feature_checks import settle_runs_late_lane
from scripts.swarm import fresh_proof
from scripts.tick import engine

CHECK = "settle-runs-late-lane"


@pytest.mark.feature("tick-settle-after-finished-prerequisites")
def test_the_registered_check_proves_late_completion_and_dropped_requirement_suppression() -> None:
    assert fresh_proof.CHECKS[CHECK] is settle_runs_late_lane.check
    assert fresh_proof.CHECKS[CHECK]() is True


@pytest.mark.feature("tick-settle-after-finished-prerequisites")
@pytest.mark.parametrize("fault", ["lane", "dropped", "records"])
def test_the_check_refuses_regressed_admission_or_missing_execution(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    if fault == "lane":
        monkeypatch.setattr(engine, "_completing", lambda step: False)
    elif fault == "dropped":
        monkeypatch.setattr(
            engine,
            "_drops",
            lambda step, dropped, found: not engine._completing(step) and found.lane(step.lane).expired,
        )
    else:
        monkeypatch.setattr(engine, "run_graph", lambda *args, **kwargs: ())
    assert fresh_proof.CHECKS[CHECK]() is False
