import pytest

from scripts.tick.engine import SLOW
from scripts.tick.steps import pass_domains
from scripts.tick.steps.report import STEPS


@pytest.mark.feature("tick-health-findings-worker")
def test_health_findings() -> None:
    step = next(step for step in STEPS if step.name == "health findings")
    assert (step.group, step.lane, step.floor_s, step.interval_s) == ("wrapper events", SLOW, 8.0, 60)
    assert step.needs == frozenset({"tick view"})
    assert pass_domains("found") <= step.writes
    assert step.effects == frozenset({"coordination", "host"})
    assert step.feature == "tick-health-findings-worker"
