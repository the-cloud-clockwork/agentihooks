"""Worker agents launch at high or below by default, and a saved or lane effort above the swarm range is lowered."""

import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.profiles import binding
from scripts.swarm import effort_range, model_pick, troubleshooting_crew
from scripts.swarm.store import SwarmConfig
from scripts.swarm.templates import DEFAULT_PROFILES
from scripts.swarm_ledger import api_service
from tests.swarm.test_cli import env, run  # noqa: F401
from tests.swarm.test_runtime import SEAT_TASKS, _launched, _passed, _resuming

HANDOFF = "# Handoff\n<!-- handoff complete -->"


def _handoff(lane: str, effort: str) -> dict[str, Any]:
    launch = {"profile": DEFAULT_PROFILES[lane], "harness": "claude", "model": "opus", "effort": effort}
    return {**SEAT_TASKS[lane], "handoff": HANDOFF, "handoff_envelope": {"launch": launch}}


@pytest.mark.feature("worker-effort-ceiling")
def test_the_default_swarm_range_is_medium_to_high() -> None:
    config = SwarmConfig("sw", "/repo", 0, 0)
    assert (config.effort_min, config.effort_max) == ("medium", "high")


@pytest.mark.feature("worker-effort-ceiling")
@pytest.mark.parametrize("lane", ["eng", "ci", "plan"])
@pytest.mark.parametrize("saved", ["xhigh", "max"])
def test_a_lane_successor_with_a_saved_effort_above_the_range_launches_at_high(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lane: str, saved: str
) -> None:
    assert _launched(tmp_path, monkeypatch, lane, _handoff(lane, saved)) == ["--model", "opus", "--effort", "high"]


@pytest.mark.feature("worker-effort-ceiling")
@pytest.mark.parametrize("saved", ["xhigh", "max"])
@pytest.mark.parametrize("configured", [None, ("medium", "high"), ("low", "medium")])
def test_a_resumed_worker_with_a_saved_effort_above_the_range_is_lowered_into_it(
    tmp_path: Path, saved: str, configured: tuple[str, str] | None
) -> None:
    runtime, config, agent, seen = _resuming(tmp_path, "c0ffee")
    if configured:
        config.effort_min, config.effort_max = configured
    runtime.resume(config, replace(agent, model="opus", effort=saved), "Continue the task")
    expected = configured[1] if configured else "high"
    assert _passed(seen["runs"][0])[-4:] == ["--model", "opus", "--effort", expected]


@pytest.mark.feature("worker-effort-ceiling")
@pytest.mark.parametrize("saved", ["xhigh", "max"])
def test_a_worker_quota_transfer_above_the_range_continues_at_its_edge(
    monkeypatch: pytest.MonkeyPatch, saved: str
) -> None:
    environ = {"AGENTIHOOKS_RUN_MODEL": "opus", "AGENTIHOOKS_RUN_EFFORT": saved}
    monkeypatch.setattr(binding, "process", lambda: (123, "claude", environ, "original"))
    swarm = {"AGENTIHOOKS_SWARM_EFFORT_RANGE": "medium:high", "AGENTIHOOKS_SWARM_LANE": "eng"}
    assert binding.continuation([], "claude", swarm) == ["--model", "opus", "--effort", "high"]


@pytest.mark.feature("worker-effort-ceiling")
def test_lowering_the_range_lowers_the_lane_efforts_above_it(env: Any) -> None:  # noqa: F811
    store, _, _ = env
    run("sw", "create", "--repo", "/repo")
    assert run("sw", "set", "effort-max=xhigh") == 0
    assert run("sw", "set", "eng-effort=xhigh", "ci-effort=xhigh", "plan-effort=medium") == 0
    assert run("sw", "set", "effort-max=high") == 0
    lanes = store.config("sw").lanes
    assert (lanes["eng"]["effort"], lanes["ci"]["effort"], lanes["plan"]["effort"]) == ("high", "high", "medium")


@pytest.mark.feature("worker-effort-ceiling")
def test_raising_only_the_range_floor_moves_a_lane_effort_below_it_into_the_range(env: Any) -> None:  # noqa: F811
    store, _, _ = env
    run("sw", "create", "--repo", "/repo")
    assert run("sw", "set", "effort-min=low") == 0
    assert run("sw", "set", "eng-effort=low") == 0
    assert run("sw", "set", "effort-min=medium") == 0
    assert store.config("sw").lanes["eng"]["effort"] == "medium"


@pytest.mark.feature("worker-effort-ceiling")
def test_the_panel_lowers_the_range_below_a_lane_effort_and_still_refuses_a_broken_range(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = SwarmConfig("sw", "/repo", 0, 0, effort_min="medium", effort_max="max", lanes={"eng": {"effort": "max"}})
    monkeypatch.setattr(api_service.server, "swarm_store", lambda: SimpleNamespace(config=lambda slug: config))
    assert api_service.effort_refusal("sw", {"action": "set", "effort_max": "high"}) is None
    assert api_service.effort_refusal("sw", {"action": "set", "effort_min": "xhigh", "effort_max": "high"})


@pytest.mark.feature("worker-effort-ceiling")
def test_no_model_pick_band_step_runs_above_high() -> None:
    high = effort_range.rank("high")
    assert effort_range.rank(model_pick.SONNET_EFFORT) == high
    assert all((effort_range.rank(effort) or 0) <= (high or 0) for _, effort in model_pick.STEPS)
    for harness in ("claude", "codex"):
        for difficulty in ("S", "M", "L"):
            for rank in ("low", "normal", "urgent"):
                options = model_pick.band(harness, difficulty, rank)
                assert all((effort_range.rank(o.effort) or 0) <= (high or 0) for o in options)


@pytest.mark.feature("worker-effort-ceiling")
def test_every_troubleshooting_crew_stage_runs_at_high_by_default() -> None:
    crew = troubleshooting_crew.Crew()
    assert [stage.effort for stage in (crew.scouts, crew.fixers, crew.critics)] == ["high", "high", "high"]


@pytest.mark.feature("worker-effort-ceiling")
def test_a_crew_stage_above_high_is_refused_without_the_operators_words(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as refused:
        troubleshooting_crew.main(["plan", "sw", "--problem", "stuck", "--scouts-effort", "xhigh"])
    assert "--effort-words" in str(refused.value)
    assert capsys.readouterr().out == ""


@pytest.mark.feature("worker-effort-ceiling")
def test_the_operators_words_raise_a_crew_stage_and_the_range_and_are_recorded(
    capsys: pytest.CaptureFixture[str],
) -> None:
    words = "run the scouts at xhigh this time"
    argv = ["plan", "sw", "--problem", "stuck", "--scouts-effort", "xhigh", "--effort-words", words]
    assert troubleshooting_crew.main(argv) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["effort_words"] == words
    assert printed["stages"][0]["effort"] == "xhigh"
    assert words in printed["cron"]["prompt"]
    stage = troubleshooting_crew.Stage(5, "opus", "xhigh")
    assert "effort-max=xhigh" in troubleshooting_crew.lane_commands("sw", stage)[0]


@pytest.mark.feature("worker-effort-ceiling")
def test_the_crew_command_line_carries_no_operator_words_by_default() -> None:
    assert troubleshooting_crew.parser().parse_args(["plan", "sw"]).effort_words == ""


@pytest.mark.feature("worker-effort-ceiling")
@pytest.mark.parametrize("words", ["", "run the scouts at xhigh this time"])
def test_a_running_crew_keeps_the_operators_words_it_saved(words: str) -> None:
    stage = {"count": 5, "model": "opus", "effort": "xhigh" if words else "high"}
    saved: dict[str, Any] = {role: stage for role in troubleshooting_crew.ROLES} | {"harden": True}
    if words:
        saved["effort_words"] = words
    args = troubleshooting_crew.parser().parse_args(["harden", "sw"])
    assert troubleshooting_crew.crew_from(args, saved).effort_words == words
