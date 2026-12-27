"""The fresh session check of the lane rows answers no once the counts or the rows of the metrics column break."""

from typing import Any

import pytest

from scripts.feature_checks import swarm_lane_metrics, swarm_lane_row_pick
from scripts.swarm import fresh_proof, status

pytestmark = pytest.mark.unit


def scripts() -> list[str]:
    return [(swarm_lane_row_pick.MODULES / name).read_text(encoding="utf-8") for name in ("stats.js", "state.js")]


@pytest.mark.feature("swarm-lane-metrics")
def test_the_registered_check_passes_on_the_installed_package() -> None:
    assert fresh_proof.CHECKS["swarm-lane-metrics"] is swarm_lane_metrics.answers
    assert swarm_lane_metrics.answers() is True


@pytest.mark.parametrize("key", ["tasks", "agents", "share", "intent"])
@pytest.mark.feature("swarm-lane-metrics")
def test_the_check_fails_once_a_count_breaks(monkeypatch: pytest.MonkeyPatch, key: str) -> None:
    counted = status.lane_rows

    def broken(*given: Any) -> dict[str, dict[str, Any]]:
        return {lane: {**row, key: None} for lane, row in counted(*given).items()}

    monkeypatch.setattr(status, "lane_rows", broken)
    assert swarm_lane_metrics.answers() is False


@pytest.mark.parametrize(
    ("kept", "broken"),
    [
        ("...laneRows(row, tasks),", ""),
        ("intent || undefined", "undefined"),
        ("${agents} of ${share} agents", "${agents} agents"),
        ('t.state !== "done"', "true"),
        ("function laneRows(row, tasks) {", "function laneRows(row, tasks) { throw 1;"),
    ],
    ids=["no rows", "no intent", "no share", "done task counted", "does not run"],
)
@pytest.mark.feature("swarm-lane-metrics")
def test_the_check_fails_once_the_rows_break(kept: str, broken: str) -> None:
    stats, state = scripts()
    assert stats.count(kept) == 1
    assert swarm_lane_metrics.shown(stats.replace(kept, broken), state) != swarm_lane_metrics.SHOWN
