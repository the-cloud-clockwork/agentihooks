"""Only the front door master runs at xhigh; every other master seat launches, hands off and resumes at high."""

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.handoff import envelope
from scripts.swarm import effort_range, master_launch, successor_fill
from scripts.swarm.store import AgentRecord, SwarmConfig
from tests.swarm.test_runtime import SEAT_TASKS, _launched, _passed, _resuming


@pytest.mark.feature("master-effort-front-door")
@pytest.mark.parametrize("handoff", [None, "# Handoff\n<!-- handoff complete -->"])
def test_a_second_master_seat_launches_at_high(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, handoff: str | None
) -> None:
    task = {**SEAT_TASKS["master"], **({"handoff": handoff} if handoff else {})}
    assert _launched(tmp_path, monkeypatch, "master", task) == ["--model", "fable", "--effort", "high"]


@pytest.mark.feature("master-effort-front-door")
@pytest.mark.parametrize(
    "seat,expected", [("master-2@sw", "high"), ("master-3@sw", "high"), ("master@sw", "xhigh"), ("", "xhigh")]
)
@pytest.mark.parametrize("saved", ["low", "high", "xhigh", "max"])
def test_a_resumed_master_runs_xhigh_only_in_the_front_door_seat(
    tmp_path: Path, seat: str, expected: str, saved: str
) -> None:
    runtime, config, agent, seen = _resuming(tmp_path, "c0ffee")
    config.effort_min, config.effort_max = "medium", "high"
    master = replace(agent, lane="master", task="master", profile="master", model="opus", effort=saved, seat=seat)
    runtime.resume(config, master, "Continue the restored master")
    assert _passed(seen["runs"][0])[-4:] == ["--model", "fable", "--effort", expected]


@pytest.mark.feature("master-effort-front-door")
@pytest.mark.parametrize("configured", [("medium", "high"), ("low", "medium"), ("medium", "max")])
def test_bounds_hold_a_second_master_at_high_and_lift_the_front_door_to_xhigh(configured: tuple[str, str]) -> None:
    config = SwarmConfig("sw", "/repo", 0, 0, effort_min=configured[0], effort_max=configured[1])
    assert effort_range.bounds(config, "master", False) == ("high", "high")
    assert effort_range.bounds(config, "master") == ("high", "high")
    assert effort_range.bounds(config, "master", True) == ("xhigh", "xhigh")


@pytest.mark.feature("master-effort-front-door")
@pytest.mark.parametrize(
    "argv,expected",
    [
        (["--model", "opus", "--effort", "high"], ("high", "high")),
        (["--model", "opus", "--effort", "xhigh"], ("xhigh", "xhigh")),
        (["-m", "gpt-6.1-sol", "-c", 'model_reasoning_effort="high"'], ("high", "high")),
        (["-m", "gpt-6.1-sol", "-c", 'model_reasoning_effort="xhigh"'], ("xhigh", "xhigh")),
        (["--model", "opus"], ("high", "high")),
        (["--model", "opus", "--effort"], ("high", "high")),
        (["-m", "gpt-6.1-sol", "-c", 'model_reasoning_effort="bogus"'], ("high", "high")),
    ],
)
def test_a_master_child_range_is_pinned_to_the_effort_its_seat_launched_at(
    argv: list[str], expected: tuple[str, str]
) -> None:
    config = SwarmConfig("sw", "/repo", 0, 0, effort_min="medium", effort_max="max")
    assert effort_range.child(config, "master", argv) == expected
    assert effort_range.child(config, "eng", argv) == ("medium", "max")


@pytest.mark.feature("master-effort-front-door")
@pytest.mark.parametrize("harness", ["claude", "codex"])
@pytest.mark.parametrize("saved", ["", "low", "xhigh", "max"])
def test_fill_gives_a_second_master_high_and_the_front_door_xhigh(harness: str, saved: str) -> None:
    config = SwarmConfig("sw", "/repo", 0, 0, effort_min="medium", effort_max="high")
    assert master_launch.fill({"harness": harness, "effort": saved}, config, False)["effort"] == "high"
    assert master_launch.fill({"harness": harness, "effort": saved}, config)["effort"] == "xhigh"


@pytest.mark.feature("master-effort-front-door")
@pytest.mark.parametrize("seat,expected", [("master-2@sw", "high"), ("master@sw", "xhigh"), ("", "xhigh")])
def test_the_handoff_envelope_carries_high_for_a_second_master_and_xhigh_at_the_front_door(
    seat: str, expected: str
) -> None:
    config = SwarmConfig("sw", "/repo", 0, 0, effort_min="medium", effort_max="high")
    store: Any = SimpleNamespace(config=lambda slug: config)
    agent = AgentRecord(
        "master@sw-0002", "master", "master", harness="claude", profile="master", model="opus", effort="max", seat=seat
    )
    assert envelope._launch(store, "sw", agent)["effort"] == expected


@pytest.mark.feature("master-effort-front-door")
@pytest.mark.parametrize("seat,expected", [("master-2@sw", "high"), ("master@sw", "xhigh")])
def test_a_master_successor_fill_names_its_own_seat_effort(seat: str, expected: str) -> None:
    config = SwarmConfig("sw", "/repo", 0, 0, effort_min="medium", effort_max="high")
    primed = {"seat": seat, "handoff_envelope": {"launch": {"harness": "claude", "model": "opus"}}}
    assert successor_fill.task(primed, config, "master")["handoff_envelope"]["launch"]["effort"] == expected


@pytest.mark.feature("master-effort-front-door")
def test_a_master_successor_with_no_seat_is_the_front_door_and_fills_xhigh() -> None:
    config = SwarmConfig("sw", "/repo", 0, 0, effort_min="medium", effort_max="high")
    primed = {"handoff_envelope": {"launch": {"harness": "claude", "model": "opus"}}}
    assert successor_fill.task(primed, config, "master")["handoff_envelope"]["launch"]["effort"] == "xhigh"


@pytest.mark.feature("master-effort-front-door")
@pytest.mark.parametrize("seat,expected", [("master-2@sw", "high"), ("master@sw", "xhigh"), ("", "xhigh")])
def test_a_master_task_fills_its_assignment_and_handoff_launch_by_its_own_seat(seat: str, expected: str) -> None:
    config = SwarmConfig("sw", "/repo", 0, 0, effort_min="medium", effort_max="high")
    saved = {"harness": "claude", "effort": "xhigh"}
    task = {
        "seat": seat,
        "launch_assignment": saved,
        "handoff": "# Handoff\n<!-- handoff complete -->",
        "handoff_envelope": {"launch": saved},
    }
    filled = master_launch._filled(task, config)
    assert filled["launch_assignment"]["effort"] == expected
    assert filled["handoff_envelope"]["launch"]["effort"] == expected
