"""The fresh session check of the start beside an old Redis volume answers no once the chart or the start drops it."""

import subprocess

import pytest

from scripts.feature_checks import chart_old_volume
from scripts.inbox import old_volume
from scripts.swarm import fresh_proof
from tests.swarm.test_chart_refuses_redis import PLAIN, helm

pytestmark = pytest.mark.unit
CHECK = "chart-old-volume-stops"


@pytest.mark.feature("stack-starts-on-records")
@pytest.mark.parametrize(
    ("plain", "code", "passes"),
    [
        (PLAIN, 0, True),
        (PLAIN, 1, False),
        (PLAIN.replace(chart_old_volume.TOLD, ""), 0, False),
        (PLAIN.replace(chart_old_volume.RULE, ""), 0, False),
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
    monkeypatch.setattr(subprocess, "run", helm())
    monkeypatch.setattr(old_volume, "refuse", lambda environ: None)
    assert not fresh_proof.CHECKS[CHECK]()
