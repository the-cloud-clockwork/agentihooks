"""The fresh session check of the lane rows answers no once the counts or the rows of the metrics column break."""

import os
import subprocess
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from scripts.feature_checks import hive_pod_order, page_burst_load, swarm_lane_metrics, swarm_lane_row_pick
from scripts.swarm import fresh_proof, lab_start_check, status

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


on_each_node_check = pytest.mark.parametrize(
    ("limited", "answers"),
    [
        (swarm_lane_row_pick, swarm_lane_metrics.answers),
        (hive_pod_order, hive_pod_order.in_order),
        (page_burst_load, page_burst_load.read_again),
    ],
    ids=["lane metrics", "pod order", "page burst"],
)


def node_needs(monkeypatch: pytest.MonkeyPatch, needed_s: float) -> None:
    """Let the start of node take this long, without waiting for it."""
    real_run = subprocess.run

    def run(argv: list[str], *, timeout: float, **options: Any) -> subprocess.CompletedProcess[str]:
        if needed_s > timeout:
            raise subprocess.TimeoutExpired(argv, timeout)
        return real_run(argv, timeout=timeout, **options)

    monkeypatch.setattr(subprocess, "run", run)


@on_each_node_check
@pytest.mark.feature("swarm-lane-metrics")
def test_a_node_that_starts_as_slowly_as_on_the_stalled_runner_still_answers(
    monkeypatch: pytest.MonkeyPatch, limited: ModuleType, answers: Callable[[], bool]
) -> None:
    node_needs(monkeypatch, 6.1)
    assert answers() is True


@on_each_node_check
@pytest.mark.feature("swarm-lane-metrics")
def test_the_check_gives_up_before_the_minute_a_test_or_a_receipt_gets(
    monkeypatch: pytest.MonkeyPatch, limited: ModuleType, answers: Callable[[], bool]
) -> None:
    node_needs(monkeypatch, 30)
    with pytest.raises(lab_start_check.CannotTell, match="no answer: TimeoutExpired"):
        answers()


@on_each_node_check
@pytest.mark.feature("swarm-lane-metrics")
def test_a_node_that_never_answers_is_ended_after_one_start(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, limited: ModuleType, answers: Callable[[], bool]
) -> None:
    node = tmp_path / "node"
    node.write_text("#!/bin/sh\nexec sleep 50\n")
    node.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(limited, "WITHIN_S", 1)
    real_run = subprocess.run
    starts: list[list[str]] = []

    def run(argv: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        starts.append(argv)
        return real_run(argv, **options)

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(lab_start_check.CannotTell, match="no answer: TimeoutExpired"):
        answers()
    assert [argv[0] for argv in starts] == [str(node)]
