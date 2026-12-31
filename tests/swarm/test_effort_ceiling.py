"""Nobody runs at max, the expert lane included: every swarm range, lane and crew stage stops at xhigh, and any
launch asking for max is held at xhigh."""

import re
from dataclasses import replace
from pathlib import Path

import pytest

from scripts import init_agent, select_profile
from scripts.profiles import binding
from scripts.swarm import effort_range, expert_launch, runtime, troubleshooting_crew
from scripts.swarm.model_pick import ModelPick
from scripts.swarm.store import SwarmConfig

pytestmark = pytest.mark.unit

CONFIG = SwarmConfig("sw", "/repo", 1, 1)


@pytest.mark.feature("effort-ceiling-xhigh")
@pytest.mark.parametrize("bounds", [("medium", "max"), ("max", "max")])
def test_a_swarm_range_reaching_max_is_refused(bounds: tuple[str, str]) -> None:
    assert effort_range.refusal(bounds, {}) == (
        "effort-min and effort-max are one of low, medium, high, xhigh; nobody runs at max"
    )


@pytest.mark.feature("effort-ceiling-xhigh")
def test_a_lane_at_max_is_refused_inside_the_widest_range() -> None:
    refused = effort_range.refusal(("low", "xhigh"), {"eng": {"effort": "max"}})
    assert refused == "lane eng effort max is outside the swarm effort range low to xhigh"


@pytest.mark.feature("effort-ceiling-xhigh")
@pytest.mark.parametrize("lane", ["eng", "ci", "plan", "slave", "expert", "master"])
def test_a_launch_asking_for_max_is_held_at_xhigh_in_every_lane(lane: str) -> None:
    config = replace(CONFIG, effort_min="medium", effort_max="max")
    bounds = effort_range.bounds(config, lane, True)
    assert effort_range.clamp("claude", "max", bounds) in effort_range.LEVELS
    assert effort_range.clamp("claude", "max", ("low", "max")) == "xhigh"


@pytest.mark.feature("effort-ceiling-xhigh")
@pytest.mark.parametrize("lane", ["eng", "ci", "plan", "slave", "dispatch", "master", "expert", ""])
def test_every_launch_step_holds_max_at_xhigh_or_under_in_every_lane(
    lane: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    environ = {"AGENTIHOOKS_SWARM_LANE": lane, effort_range.VARIABLE: "low:max"}
    asked = ["--effort", "max"]
    expected = "high" if lane == "expert" else "xhigh"
    picked = expert_launch.pin(lane, ModelPick("fable", "max", source="handoff"), "claude", "max")
    assert runtime._model_args("claude", picked.__dict__, {}, ("low", "max")) == [
        *("--model", "fable"),
        *("--effort", expected),
    ]
    assert effort_range.launch_args("claude", asked, environ) == ["--effort", expected]
    assert init_agent.model_effort("claude", asked, environ)[1] == expected
    assert select_profile._effort("claude", "max", lane) == expected
    monkeypatch.setattr(binding, "process", lambda: (1, "claude", {"AGENTIHOOKS_RUN_MODEL": "fable"}, "a1"))
    assert binding.continuation(asked, "claude", environ)[-2:] == ["--effort", expected]


@pytest.mark.feature("expert-kind-and-launch-pin")
@pytest.mark.parametrize("effort", ["high", "xhigh"])
def test_every_launch_step_keeps_the_effort_an_expert_launch_names(
    effort: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    environ = {"AGENTIHOOKS_SWARM_LANE": "expert", effort_range.VARIABLE: "xhigh:xhigh"}
    asked = ["--effort", effort]
    expected = ["--effort", "high"]
    assert effort_range.launch_args("claude", asked, environ) == expected
    assert init_agent.model_effort("claude", asked, environ)[1] == "high"
    assert select_profile._effort("claude", effort, "expert") == "high"
    monkeypatch.setattr(binding, "process", lambda: (1, "claude", {"AGENTIHOOKS_RUN_MODEL": "fable"}, "a1"))
    assert binding.continuation(asked, "claude", environ) == ["--model", "fable", *expected]
    assert capsys.readouterr().err == ""


@pytest.mark.feature("effort-ceiling-xhigh")
def test_an_expert_launch_takes_max_only_from_its_own_effort_flag_on_claude() -> None:
    environ = {
        "AGENTIHOOKS_SWARM_LANE": "expert",
        effort_range.VARIABLE: "xhigh:xhigh",
        "AGENTIHOOKS_CLAUDE_EFFORT": "max",
    }
    assert effort_range.launch_args("claude", [], environ) == ["--effort", "high"]
    assert init_agent.model_effort("claude", [], environ)[1] == "high"
    codex = ["-c", 'model_reasoning_effort="max"']
    assert init_agent.model_effort("codex", codex, environ)[1] == "xhigh"
    assert select_profile._effort("codex", "max", "expert") == "xhigh"


@pytest.mark.feature("effort-ceiling-xhigh")
def test_an_agent_an_expert_launches_itself_is_held_at_xhigh() -> None:
    seat = {
        "AGENTIHOOKS_SWARM": "sw",
        "AGENTIHOOKS_SWARM_LANE": "expert",
        "AGENTIHOOKS_AGENT_NAME": "expert@a1b2c3-0001",
        effort_range.VARIABLE: "xhigh:xhigh",
    }
    child = init_agent._launch_environ(seat, "helper", False)
    assert effort_range.launch_args("claude", ["--effort", "max"], child) == ["--effort", "xhigh"]
    assert init_agent.model_effort("claude", ["--effort", "max"], child)[1] == "xhigh"


@pytest.mark.feature("effort-ceiling-xhigh")
def test_a_crew_stage_at_max_is_refused_before_any_write() -> None:
    with pytest.raises(SystemExit):
        troubleshooting_crew.parser().parse_args(["plan", "sw", "--scouts-effort", "max"])
    args = troubleshooting_crew.parser().parse_args(["plan", "sw", "--scouts-effort", "xhigh", "--effort-words", "go"])
    assert troubleshooting_crew.crew_from(args, None).scouts.effort == "xhigh"


@pytest.mark.feature("effort-ceiling-xhigh")
def test_no_effort_ladder_offers_max_and_a_recorded_max_resumes_at_xhigh() -> None:
    assert all("max" not in levels for levels in effort_range.EFFORTS.values())
    assert effort_range.LEVELS == ("low", "medium", "high", "xhigh")
    assert (effort_range.named("claude", "max"), effort_range.named("codex", "max")) == ("xhigh", "xhigh")


@pytest.mark.feature("effort-ceiling-xhigh")
def test_every_crew_launch_and_the_crew_order_text_stop_at_xhigh() -> None:
    crew = troubleshooting_crew
    saved = {role: {"count": 1, "model": "opus", "effort": "max"} for role in crew.ROLES}
    args = crew.parser().parse_args(["plan", "sw", "--effort-words", "go"])
    loaded = crew.crew_from(args, {**saved, "harden": True, "effort_words": "go"})
    assert {loaded.scouts.effort, loaded.fixers.effort, loaded.critics.effort} == {"xhigh"}
    assert crew.lane_commands("sw", crew.Stage(5, "opus", "max")) == [
        ["agentihooks", "swarm", "sw", "set", "eng-model=opus", "eng-effort=xhigh", "effort-max=xhigh"]
    ]
    critics = crew.critic_agents(crew.Crew(critics=crew.Stage(2, "fable", "max")), crew.State("c", "p", {}))
    assert [agent["effort"] for agent in critics] == ["xhigh", "xhigh"]
    assert "5 scouts agents running opus effort xhigh each" in crew.ORDER
    assert re.search(r"\bmax\b", crew.ORDER) is None


@pytest.mark.feature("effort-ceiling-xhigh")
def test_no_shipped_script_skill_or_doc_sets_an_agent_to_max() -> None:
    root = Path(__file__).parents[2]
    sending = re.compile(r"(effort-max|-effort|eng-effort|effort-min)[= ]max\b")
    shipped = [*root.glob("scripts/**/*.sh"), *root.glob("profiles/**/*.md"), *root.glob("docs/**/*.md")]
    assert [str(path.relative_to(root)) for path in shipped if sending.search(path.read_text())] == []


@pytest.mark.feature("effort-ceiling-xhigh")
@pytest.mark.parametrize(("text", "held"), [("medium:max", ("medium", "xhigh")), ("max:max", ("xhigh", "xhigh"))])
def test_a_handed_range_reaching_max_is_held_at_xhigh(text: str, held: tuple[str, str]) -> None:
    assert effort_range.parse(text) == held


@pytest.mark.feature("effort-ceiling-xhigh")
def test_a_swarm_stored_at_max_reads_at_xhigh_and_still_takes_lane_changes() -> None:
    import json
    from unittest.mock import patch

    from scripts.swarm.store import RedisStore
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    store.create(CONFIG)
    stored = {"effort_min": "max", "effort_max": "max", "lanes": json.dumps({"eng": {"effort": "max"}})}
    store.redis.hset(store.key("sw", "config"), mapping=stored)
    config = store.config("sw")
    assert (config.effort_min, config.effort_max, config.lanes["eng"]["effort"]) == ("xhigh", "xhigh", "xhigh")
    with patch("scripts.swarm.model_catalog.catalog", return_value={"claude": [{"model": "fable"}], "codex": []}):
        changed = store.update("sw", lanes={**config.lanes, "master": {"model": "fable"}})
    assert changed.lanes["master"]["model"] == "fable"
