"""The fresh session check of the start beside an old Redis volume answers no once the chart or the start drops it."""

import subprocess

import pytest

from scripts.feature_checks import chart_old_volume
from scripts.inbox import old_volume
from scripts.swarm import fresh_proof
from tests.swarm.test_chart_refuses_redis import helm

pytestmark = pytest.mark.unit
CHECK = "chart-old-volume-stops"
ASKS = 'told: {value: "apps/data-swarm-agentihooks-swarm-redis-0"}\nrule: {resources: [persistentvolumeclaims]}\n'


@pytest.mark.feature("stack-starts-on-records")
@pytest.mark.parametrize(
    ("plain", "code", "passes"),
    [
        (ASKS, 0, True),
        (ASKS, 1, False),
        (ASKS.replace(chart_old_volume.TOLD, ""), 0, False),
        (ASKS.replace(chart_old_volume.RULE, ""), 0, False),
    ],
    ids=["holds", "no-render", "not-told", "no-role"],
)
def test_the_published_chart_check_fails_once_the_chart_asks_for_no_old_volume(
    monkeypatch: pytest.MonkeyPatch, plain: str, code: int, passes: bool
) -> None:
    monkeypatch.setattr(subprocess, "run", helm(plain=plain, code=code))
    assert fresh_proof.CHECKS[CHECK]() is passes


@pytest.mark.feature("stack-starts-on-records")
def test_the_published_chart_check_fails_once_the_start_no_longer_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(subprocess, "run", helm(plain=ASKS))
    monkeypatch.setattr(old_volume, "refuse", lambda environ: None)
    assert not fresh_proof.CHECKS[CHECK]()
