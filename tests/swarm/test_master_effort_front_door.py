"""Only the front door master runs at xhigh; every other master seat launches, hands off and resumes at high."""

from dataclasses import replace
from pathlib import Path

import pytest

from tests.swarm.test_runtime import SEAT_TASKS, _launched, _passed, _resuming


@pytest.mark.feature("master-effort-front-door")
@pytest.mark.parametrize("handoff", [None, "# Handoff\n<!-- handoff complete -->"])
def test_a_second_master_seat_launches_at_high(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, handoff: str | None
) -> None:
    task = {**SEAT_TASKS["master"], **({"handoff": handoff} if handoff else {})}
    assert _launched(tmp_path, monkeypatch, "master", task) == ["--model", "opus", "--effort", "high"]


@pytest.mark.feature("master-effort-front-door")
@pytest.mark.parametrize(
    "seat,expected", [("master-2@sw", "high"), ("master-3@sw", "high"), ("master@sw", "xhigh"), ("", "xhigh")]
)
@pytest.mark.parametrize("saved", ["low", "high", "xhigh", "max"])
def test_a_resumed_master_runs_xhigh_only_in_the_front_door_seat(
    tmp_path: Path, seat: str, expected: str, saved: str
) -> None:
    runtime, config, agent, seen = _resuming(tmp_path, "c0ffee")
    config.effort_min, config.effort_max = "medium", "max"
    master = replace(agent, lane="master", task="master", profile="master", model="opus", effort=saved, seat=seat)
    runtime.resume(config, master, "Continue the restored master")
    assert _passed(seen["runs"][0])[-4:] == ["--model", "opus", "--effort", expected]
