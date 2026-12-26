"""The swarm stores three lane weights and one optional intent line per swarm lane, set by the operator or its master."""

import argparse
import json
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.feature_checks import lane_settings_stored
from scripts.swarm import cli, commands, fresh_proof, lane_settings
from scripts.swarm.store import SwarmConfig, SwarmError
from tests.swarm import test_status_member_reads
from tests.swarm.test_master_clearance import ENGINEER, MASTER, STRANGER, acting, swarm  # noqa: F401

pytestmark = pytest.mark.unit

WHY = "lane weights must be three whole numbers from 0 to 100 that add up to 100, with lane 1 above 0"


def as_operator(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGENTIHOOKS_AGENT_NAME", raising=False)
    monkeypatch.delenv("AGENTIHOOKS_SWARM", raising=False)


def held(store: Any) -> tuple[list[int], dict[int, str]]:
    config = store.config("demo")
    return config.lane_weights, config.lane_intents


@pytest.mark.feature("swarm-lane-settings")
def test_a_swarm_stored_before_the_setting_reads_the_default(swarm: Any) -> None:  # noqa: F811
    store, _ = swarm
    store.redis.hdel(store.key("demo", "config"), "lane_weights", "lane_intents")
    assert held(store) == ([60, 20, 20], {})


@pytest.mark.feature("swarm-lane-settings")
@pytest.mark.parametrize("caller", ["operator", "master"])
def test_the_operator_and_a_master_set_the_weights_and_an_intent(
    swarm: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caller: str,
) -> None:
    store, ledger = swarm
    if caller == "master":
        acting(monkeypatch, MASTER, "demo")
    else:
        as_operator(monkeypatch)
    assert cli.main(["demo", "set", "lane-weights=50,30,20", "lane-2-intent=Doc items, a=b first"]) == 0
    assert held(store) == ([50, 30, 20], {2: "Doc items, a=b first"})
    reply = json.loads(capsys.readouterr().out.splitlines()[0])
    assert (reply["lane_weights"], reply["lane_intents"]) == ([50, 30, 20], {"2": "Doc items, a=b first"})
    if caller == "master":
        assert ledger.notes == [
            "master a1b2c3 0001 changed lane weights from 60,20,20 to 50,30,20, "
            "lane 2 intent from unset to Doc items, a=b first."
        ]


@pytest.mark.feature("swarm-lane-settings")
def test_the_short_form_without_set_stores_the_weights(
    swarm: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, _ = swarm
    as_operator(monkeypatch)
    assert cli.main(["demo", "lane-weights=100,0,0"]) == 0
    assert held(store) == ([100, 0, 0], {})


@pytest.mark.feature("swarm-lane-settings")
@pytest.mark.parametrize("value", ["50,20,20", "60,20", "60,20,x", "0,50,50", "120,-10,-10", ""])
def test_broken_weights_are_refused_with_a_plain_reason(
    swarm: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    value: str,
) -> None:
    store, _ = swarm
    as_operator(monkeypatch)
    assert cli.main(["demo", "set", f"lane-weights={value}"]) == 1
    assert WHY in capsys.readouterr().err
    assert held(store) == ([60, 20, 20], {})


@pytest.mark.feature("swarm-lane-settings")
@pytest.mark.parametrize("weights", [[60.0, 20, 20], [True, 99, 0], [60, 20, 20, 0]])
def test_the_config_refuses_weights_that_are_not_three_whole_numbers(weights: list[Any]) -> None:
    with pytest.raises(SwarmError, match=WHY):
        SwarmConfig("demo", "/repo", 1, 1, lane_weights=weights)


@pytest.mark.feature("swarm-lane-settings")
@pytest.mark.parametrize("intents", [{4: "no such lane"}, {1: "two\nlines"}, {1: ""}])
def test_the_config_refuses_an_unknown_lane_and_an_intent_that_is_not_one_line(intents: dict[int, str]) -> None:
    with pytest.raises(SwarmError, match="a lane intent is one line of text for lane 1, 2 or 3"):
        SwarmConfig("demo", "/repo", 1, 1, lane_intents=intents)


@pytest.mark.feature("swarm-lane-settings")
@pytest.mark.parametrize("caller", [(ENGINEER, "demo"), (STRANGER, "other")], ids=["engineer", "other master"])
@pytest.mark.parametrize("pair", ["lane-weights=50,30,20", "lane-1-intent=mine"])
def test_an_engineer_and_the_master_of_another_swarm_are_refused(
    swarm: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caller: tuple[str, str],
    pair: str,
) -> None:
    store, _ = swarm
    acting(monkeypatch, *caller)
    assert cli.main(["demo", "set", pair]) == 1
    assert "only the" in capsys.readouterr().err
    assert held(store) == ([60, 20, 20], {})


@pytest.mark.feature("swarm-lane-settings")
def test_the_set_command_itself_refuses_an_engineer(swarm: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    store, _ = swarm
    acting(monkeypatch, ENGINEER, "demo")
    asked = argparse.Namespace(slug="demo", name="", pairs=["lane-weights=50,30,20"])
    with pytest.raises(SwarmError, match="only the master or the operator sets the lane weights and intents"):
        cli.cmd_set(store, asked)
    assert held(store) == ([60, 20, 20], {})


@pytest.mark.feature("swarm-lane-settings")
def test_an_empty_intent_clears_only_its_lane(
    swarm: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, _ = swarm
    as_operator(monkeypatch)
    assert cli.main(["demo", "set", "lane-1-intent=Doc items", "lane-3-intent=CI lab"]) == 0
    assert held(store)[1] == {1: "Doc items", 3: "CI lab"}
    assert cli.main(["demo", "set", "lane-1-intent="]) == 0
    assert held(store)[1] == {3: "CI lab"}


@pytest.mark.feature("swarm-lane-settings")
def test_status_prints_the_weights_and_one_line_per_lane_with_an_intent(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    store = test_status_member_reads.swarm(monkeypatch, 3)
    store.update("sw", lane_weights=[50, 30, 20], lane_intents={3: "CI lab", 1: "Doc items"})
    capsys.readouterr()
    cli.cmd_status(store, SimpleNamespace(slug="sw", json=False))
    lines = capsys.readouterr().out.splitlines()
    assert "  lane weights 50,30,20  " in lines[0]
    assert lines[1:3] == ["lane 1 intent  Doc items", "lane 3 intent  CI lab"]
    assert not [line for line in lines if line.startswith("lane 2 intent")]


@pytest.mark.feature("swarm-lane-settings")
def test_the_settings_list_of_the_page_reads_a_set_back_at_once() -> None:
    published = SwarmConfig("demo", "/repo", 1, 1).__dict__
    config = SwarmConfig("demo", "/repo", 1, 1, lane_weights=[50, 30, 20], lane_intents={2: "Doc items"})
    shown = commands.live_config({"config": published}, config)
    assert (shown["lane_weights"], shown["lane_intents"]) == ([50, 30, 20], {2: "Doc items"})


@pytest.mark.feature("swarm-lane-settings")
@pytest.mark.parametrize("fault", ["", "takes any weights", "drops the intent", "asks no caller"])
def test_the_registered_check_passes_and_fails_once_the_setting_breaks(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    assert fresh_proof.CHECKS["lane-settings-stored"] is lane_settings_stored.stored
    change = lane_settings.change
    if fault == "takes any weights":
        monkeypatch.setattr(lane_settings, "refusal", lambda *_: "")
    if fault == "drops the intent":
        monkeypatch.setattr(lane_settings, "change", lambda *given: {**change(*given), "lane_intents": {}})
    if fault == "asks no caller":
        monkeypatch.setattr(lane_settings, "KEYS", ())
        monkeypatch.setitem(cli.CONFIG_KEYS, "lane-weights", "lane_weights")
        monkeypatch.setitem(cli.CONFIG_KEYS, "lane-2-intent", "lane_intents")
        monkeypatch.setattr(cli, "config_value", lambda key, value: change(key, value, {}, {}).popitem()[1])
    assert lane_settings_stored.stored() is (fault == "")
