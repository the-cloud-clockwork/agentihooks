"""The fresh session check that the step starvation alarm counts a cut run that ended with success."""

from collections.abc import Mapping
from typing import Any

import pytest

from scripts.feature_checks import cut_runs_counted
from scripts.swarm import fresh_proof
from scripts.swarm.health import step_starvation

pytestmark = pytest.mark.unit


@pytest.mark.feature("tick-step-starvation")
def test_the_registered_check_passes_while_cut_runs_that_ended_count() -> None:
    assert fresh_proof.CHECKS["step-starvation-cut-runs"] is cut_runs_counted.counted
    assert cut_runs_counted.counted() is True


@pytest.mark.feature("tick-step-starvation")
def test_the_registered_check_fails_when_the_alarm_is_told_of_no_step_that_works_inside_its_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real = step_starvation.step

    def blind(store: Any, slug: str, at: int, windows: Mapping[str, float], *_inside: Any) -> list[str]:
        return real(store, slug, at, windows)

    monkeypatch.setattr(step_starvation, "step", blind)
    assert cut_runs_counted.counted() is False


@pytest.mark.feature("tick-step-starvation")
def test_the_registered_check_fails_when_no_starvation_is_alarmed(monkeypatch: pytest.MonkeyPatch) -> None:
    def silent(*_args: Any) -> list[str]:
        return []

    monkeypatch.setattr(step_starvation, "alarm", silent)
    assert cut_runs_counted.counted() is False
