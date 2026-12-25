from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.hub import admission
from scripts.hub.launch_checks import HUNG_MS, STOPPING
from scripts.swarm import launch_check
from scripts.swarm.store import SwarmError
from tests.hub.test_admission import SLUG, ask
from tests.hub.test_admission import rig as rig
from tests.hub.test_launch_checks import bus as bus
from tests.hub.test_launch_checks import checker
from tests.hub.test_launch_checks import root_hive as root_hive

HUNG_AT = 7_000 + HUNG_MS


def answered(*_: object, **__: object) -> bool:
    return False


def contended(*_: object, **__: object) -> bool:
    raise SwarmError("agent registry kept changing")


def unexplained(*_: object, **__: object) -> bool:
    raise SwarmError


REFUSALS = [
    pytest.param(answered, "its seat changed hands during the retire", id="answered"),
    pytest.param(contended, "agent registry kept changing", id="contended"),
    pytest.param(unexplained, "the store refused to retire the agent", id="unexplained"),
]


def closed_for_others(rig: SimpleNamespace, name: str) -> None:
    generation = rig.rows["t1"].get("claim_generation", 0)
    assert rig.store.claimant(SLUG, "t1") == name
    assert [agent.name for agent in rig.store.agents(SLUG)] == [name]
    assert rig.admitter.admit(SLUG, ask(hive="hive-b", generation=generation)) is None
    assert rig.store.claimant(SLUG, "t1") == name


def opened(rig: SimpleNamespace) -> None:
    assert rig.store.agents(SLUG) == []
    assert rig.store.claimant(SLUG, "t1") is None
    assert (rig.rows["t1"]["state"], rig.rows["t1"].get("claimed_by", "")) == ("open", "")


@pytest.mark.feature("hub-release-refused-retire")
def test_a_normal_release_opens_the_task_and_says_nothing(
    rig: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    rig.admitter.admit(SLUG, ask())
    capsys.readouterr()

    assert rig.admitter.reopen(SLUG, ask()) is True

    opened(rig)
    assert capsys.readouterr().err == ""


@pytest.mark.feature("hub-release-refused-retire")
@pytest.mark.parametrize(("refuse", "reason"), REFUSALS)
def test_a_refused_retire_is_logged_and_keeps_the_task_closed_until_the_hub_check_retires_the_agent(
    rig: SimpleNamespace,
    bus: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    refuse: Callable[..., bool],
    reason: str,
) -> None:
    name = rig.admitter.admit(SLUG, ask())["name"]
    checked = launch_check.pending(rig.store, SLUG)

    with monkeypatch.context() as patched:
        patched.setattr(rig.store, "drop_agent", refuse)
        assert rig.admitter.reopen(SLUG, ask()) is False

    logged = capsys.readouterr().err
    assert f"hub: events release swarm={SLUG} task=t1 agent={name}: task kept closed" in logged
    assert reason in logged
    assert (rig.rows["t1"]["state"], rig.rows["t1"]["claimed_by"]) == ("claimed", name)
    assert rig.store.redis.get(rig.store.key(SLUG, admission.ADMITTED, "t1", "0")) is None
    assert launch_check.pending(rig.store, SLUG) == checked
    closed_for_others(rig, name)

    [action] = checker(rig, bus).check(SLUG, HUNG_AT)

    assert action.startswith(f"freed {name} and reopened t1 ")
    opened(rig)


@pytest.mark.feature("hub-release-refused-retire")
def test_a_launch_check_whose_agent_the_store_keeps_stays_and_frees_the_task_one_deadline_later(
    rig: SimpleNamespace, bus: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = rig.admitter.admit(SLUG, ask())["name"]
    checks = checker(rig, bus)

    with monkeypatch.context() as patched:
        patched.setattr(rig.store, "drop_agent", answered)
        [kept] = checks.check(SLUG, HUNG_AT)

    assert kept == (
        f"kept {name} on t1: its launch check failed on launched, but the store refused to retire it; trying again"
    )
    assert launch_check.pending(rig.store, SLUG)[name][STOPPING] == HUNG_AT
    closed_for_others(rig, name)
    assert checks.check(SLUG, HUNG_AT + launch_check.DEADLINE_MS - 1) == []

    [action] = checks.check(SLUG, HUNG_AT + launch_check.DEADLINE_MS)

    assert action.startswith(f"freed {name} and reopened t1 ")
    opened(rig)
    assert launch_check.pending(rig.store, SLUG) == {}


@pytest.mark.feature("hub-release-refused-retire")
def test_a_refused_retire_after_a_failed_claim_keeps_the_claim_under_a_hub_check(
    rig: SimpleNamespace, bus: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def down(*_: object, **__: object) -> None:
        raise ConnectionError("ledger down")

    with monkeypatch.context() as patched:
        patched.setattr(rig.store, "drop_agent", answered)
        patched.setattr(rig.ledger, "update_task", down)
        with pytest.raises(ConnectionError, match="^ledger down$"):
            rig.admitter.admit(SLUG, ask())

    [agent] = rig.store.agents(SLUG)
    assert f"task=t1 agent={agent.name}: task kept closed" in capsys.readouterr().err
    assert launch_check.pending(rig.store, SLUG) == {
        agent.name: {"task": "t1", "at": 7_000, "relaunch": True, "owner": launch_check.HUB}
    }
    closed_for_others(rig, agent.name)

    [action] = checker(rig, bus).check(SLUG, HUNG_AT)

    assert action.startswith(f"freed {agent.name} and reopened t1 ")
    opened(rig)
