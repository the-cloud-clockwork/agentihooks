"""The slave launches at its own effort and harness, read from two swarm settings, never above high."""

from dataclasses import replace
from typing import Any

import pytest

from scripts.swarm import effort_range
from scripts.swarm.store import AgentRecord, SwarmConfig
from scripts.swarm_v2.slave_seats import _launch_assignment
from tests.swarm.test_master_clearance import acting, swarm  # noqa: F401

pytestmark = pytest.mark.unit

MASTER = AgentRecord("sw-master-1", "master", "master", harness="claude", model="opus", account="acc-1", effort="xhigh")
CONFIG = SwarmConfig("demo", "/repo", 1, 1)


@pytest.mark.feature("slave-launch-settings")
def test_a_slave_launches_at_high_on_its_masters_harness_by_default() -> None:
    assigned = _launch_assignment(MASTER, CONFIG)
    assert (assigned["harness"], assigned["model"], assigned["account"], assigned["effort"]) == (
        "claude",
        "opus",
        "acc-1",
        "high",
    )


@pytest.mark.feature("slave-launch-settings")
def test_the_slave_effort_setting_picks_medium() -> None:
    assert _launch_assignment(MASTER, replace(CONFIG, slave_effort="medium"))["effort"] == "medium"


@pytest.mark.feature("slave-launch-settings")
def test_a_codex_slave_takes_the_codex_model_and_no_claude_account() -> None:
    assigned = _launch_assignment(MASTER, replace(CONFIG, slave_harness="codex"))
    assert (assigned["harness"], assigned["model"], assigned["account"], assigned["effort"]) == (
        "codex",
        CONFIG.codex_model,
        "",
        "high",
    )


@pytest.mark.feature("slave-launch-settings")
def test_the_slave_lane_range_is_medium_to_high() -> None:
    assert effort_range.bounds(CONFIG, "slave") == ("medium", "high")
    assert effort_range.bounds(CONFIG, "slave", True) == ("medium", "high")


@pytest.mark.feature("slave-launch-settings")
def test_the_set_command_stores_the_slave_effort_and_harness(swarm: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    from scripts.swarm import cli

    store, _ = swarm
    acting(monkeypatch, "master@a1b2c3-0001", "demo")
    assert cli.main(["demo", "set", "slave-effort=medium", "slave-harness=codex"]) == 0
    config = store.config("demo")
    assert (config.slave_effort, config.slave_harness) == ("medium", "codex")


@pytest.mark.feature("slave-launch-settings")
@pytest.mark.parametrize("pair", ["slave-effort=xhigh", "slave-effort=max", "slave-harness=gemini"])
def test_the_set_command_refuses_a_slave_effort_above_high_or_an_unknown_harness(
    swarm: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    pair: str,
) -> None:
    from scripts.swarm import cli

    store, _ = swarm
    acting(monkeypatch, "master@a1b2c3-0001", "demo")
    assert cli.main(["demo", "set", pair]) == 1
    assert "slave" in capsys.readouterr().err
    assert (store.config("demo").slave_effort, store.config("demo").slave_harness) == ("high", "")
