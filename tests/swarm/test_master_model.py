"""A Claude master launches on the master-model setting, Fable when it is automatic; workers stay on the swarm
model, a slave keeps its master's model and a Codex master ignores the setting."""

from dataclasses import replace
from pathlib import Path

import pytest

from scripts.swarm import default_models, model_pick, runtime
from scripts.swarm.model_pick import ModelPick
from scripts.swarm.store import AgentRecord, SwarmConfig
from scripts.swarm_v2.slave_seats import _launch_assignment
from tests.swarm.test_runtime import _launched, _passed, _resuming

pytestmark = pytest.mark.unit

CONFIG = SwarmConfig("sw", "/repo", 1, 1)
AUTO = {"agent": "auto", "model": "auto", "effort": "auto"}


@pytest.mark.feature("master-model-setting")
def test_a_claude_master_launches_on_fable_while_the_master_model_is_automatic() -> None:
    assert model_pick.master(CONFIG, "claude") == ModelPick("fable", "high", "frontier")
    assert model_pick.master(replace(CONFIG, lanes={"master": AUTO}), "claude").model == "fable"


@pytest.mark.feature("master-model-setting")
def test_a_claude_master_launches_on_the_master_model_setting() -> None:
    config = replace(CONFIG, lanes={"master": {**AUTO, "model": "sonnet"}})
    assert model_pick.master(config, "claude") == ModelPick("sonnet", "high", "frontier")


@pytest.mark.feature("master-model-setting")
def test_a_codex_master_ignores_the_master_model_setting() -> None:
    config = replace(CONFIG, codex_model="gpt-6-sol", lanes={"master": {**AUTO, "model": "gpt-6-luna"}})
    assert model_pick.master(config, "codex").model == "gpt-6-sol"


@pytest.mark.feature("master-model-setting")
def test_workers_stay_on_the_swarm_model_while_masters_run_fable() -> None:
    for lane in ("eng", "ci", "plan"):
        assert runtime._lane_default(lane, "claude", {}, CONFIG).model == default_models.DEFAULTS["claude"]
    assert runtime._lane_default("master", "claude", {}, CONFIG).model == "fable"


@pytest.mark.feature("master-model-setting")
def test_a_master_handoff_saved_on_another_model_launches_on_the_master_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = {"id": "master", "peer": "", "handoff": "continue"}
    assert _launched(tmp_path, monkeypatch, "master", task)[:2] == ["--model", "fable"]
    lanes = {name: AUTO for name in ("eng", "ci", "plan")} | {"master": {**AUTO, "model": "sonnet"}}
    assert _launched(tmp_path, monkeypatch, "master", task, lanes)[:2] == ["--model", "sonnet"]


@pytest.mark.feature("master-model-setting")
def test_a_codex_master_handoff_keeps_its_saved_codex_model(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    task = {"id": "master", "peer": "", "handoff": "continue"}
    assert _launched(tmp_path, monkeypatch, "master", task, harness="codex")[:2] == ["-m", "gpt-6.1-sol"]


@pytest.mark.feature("master-model-setting")
def test_the_slave_of_a_fable_master_keeps_its_master_model() -> None:
    master = AgentRecord("sw-master-1", "master", "master", harness="claude", model="fable", account="acc-1")
    assigned = _launch_assignment(master, CONFIG)
    assert (assigned["harness"], assigned["model"], assigned["account"]) == ("claude", "fable", "acc-1")


@pytest.mark.feature("master-model-setting")
def test_a_master_model_the_claude_catalog_does_not_list_is_refused() -> None:
    catalog = {"claude": [{"model": "fable"}], "codex": [{"model": "gpt-6.1-sol"}]}
    assert default_models.lane_refusal({"master": "gpt-6.1-sol"}, catalog) == (
        "master-model must be auto or a model listed in the claude catalog, not gpt-6.1-sol: masters run Claude"
    )
    assert default_models.lane_refusal({"master": "fable", "eng": "gpt-6.1-sol"}, catalog) == ""


@pytest.mark.feature("master-model-setting")
def test_a_stored_codex_master_model_never_reaches_a_claude_master() -> None:
    config = replace(CONFIG, lanes={"master": {**AUTO, "model": "gpt-6.1-sol"}})
    assert model_pick.master(config, "claude").model == "fable"
    assert model_pick.on_master_model("master", ModelPick("opus", "high"), "claude", config).model == "fable"


@pytest.mark.feature("master-model-setting")
@pytest.mark.parametrize(
    ("lane", "master_model", "launched"),
    [
        ("master", "auto", "fable"),
        ("master", "sonnet", "sonnet"),
        ("master", "gpt-6.1-sol", "fable"),
        ("eng", "sonnet", "opus"),
    ],
)
def test_a_resumed_claude_master_relaunches_on_the_master_model(
    tmp_path: Path, lane: str, master_model: str, launched: str
) -> None:
    runtime, config, agent, seen = _resuming(tmp_path, "c0ffee")
    config.lanes = {"master": {**AUTO, "model": master_model}}
    task = "master" if lane == "master" else agent.task
    runtime.resume(config, replace(agent, lane=lane, task=task, model="opus", effort="high"), "you were restored")
    passed = _passed(seen["runs"][0])
    assert passed[passed.index("--model") + 1] == launched
