from collections.abc import Callable
from typing import Any

import pytest

from scripts.gates import catalog, entry, modes
from scripts.inbox.store import InboxStore
from scripts.swarm import cli, long_wait
from scripts.swarm.store import AgentRecord, RedisStore
from tests.swarm import test_cli, test_long_wait

cli_env = test_cli.env
wait_rig = test_long_wait.rig
pytestmark = pytest.mark.unit
MODES = [(modes.label(mode), mode) for mode in ("enforce", "observe", "off")]


@pytest.fixture
def controlled(
    cli_env: tuple[RedisStore, Any, Any],
    wait_rig: Callable[..., test_long_wait.Rig],
    monkeypatch: pytest.MonkeyPatch,
) -> test_long_wait.Rig:
    store, ledger, _ = cli_env
    monkeypatch.delenv("AGENTIHOOKS_AGENT_NAME", raising=False)
    monkeypatch.delenv("AGENTIHOOKS_SWARM", raising=False)
    monkeypatch.setattr("hooks.context.broadcast.session_name", lambda pid: "")
    ledger.notify = lambda *args: None
    assert cli.main(["sw", "create", "--repo", "/repo"]) == 0
    store.update("sw", gates={"watch": "off"})
    held = wait_rig("")
    held.store = store
    held.inbox = InboxStore(store.redis)
    store.put_agent("sw", AgentRecord(test_long_wait.ME, "eng", "t1", seat="eng-1@sw", state="working"))
    return held


@pytest.mark.parametrize("label,mode", MODES)
@pytest.mark.parametrize("actor", ["operator", "master"])
@pytest.mark.feature("swarm-long-wait-mode-command")
def test_the_command_sets_the_mode_followed_by_the_next_pass(
    controlled: test_long_wait.Rig, monkeypatch: pytest.MonkeyPatch, label: str, mode: str, actor: str
) -> None:
    held = controlled
    if actor == "master":
        name = "master@a1b2c3-1000"
        held.store.put_agent("sw", AgentRecord(name, "master", "master", seat="master@sw"))
        monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", name)
        monkeypatch.setenv("AGENTIHOOKS_SWARM", "sw")
    assert cli.main(["sw", "set", f"long-wait-gate={label}"]) == 0
    held.gates = held.store.config("sw").gates
    assert held.gates == {"watch": "off", "long-wait": mode}
    held.wait(240, test_long_wait.TIME)
    notes = held.run()
    assert bool(held.waiting()) == bool(held.asked()) == (mode == "enforce")
    logged = long_wait.quiet.kept_lines(held.store, "sw", long_wait.LOGGED, test_long_wait.NOW)
    assert bool(logged) == (mode == "observe")
    if mode == "observe":
        assert notes == [f"would free the place of {test_long_wait.ME}: it waits until {test_long_wait.AWAY}"]
        assert logged[0]["kind"] == "observe"
    elif mode == "off":
        assert notes == []


@pytest.mark.parametrize("label,mode", MODES)
@pytest.mark.feature("swarm-long-wait-mode-command")
def test_a_checks_wait_keeps_its_place_after_the_command(controlled: test_long_wait.Rig, label: str, mode: str) -> None:
    held = controlled
    assert cli.main(["sw", "set", f"long-wait-gate={label}"]) == 0
    held.gates = held.store.config("sw").gates
    assert held.gates["long-wait"] == mode
    held.wait(240, test_long_wait.CHECKS)
    assert held.run(test_long_wait.NOW + 120 * test_long_wait.MINUTE) == []
    assert held.waiting() == held.asked() == []
    assert long_wait.quiet.kept_lines(held.store, "sw", long_wait.LOGGED, test_long_wait.NOW) == []


@pytest.mark.parametrize("label,mode", MODES)
@pytest.mark.feature("swarm-long-wait-mode-command")
def test_an_engineer_cannot_change_the_mode(
    controlled: test_long_wait.Rig,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    label: str,
    mode: str,
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", test_long_wait.ME)
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "sw")
    assert cli.main(["sw", "set", f"long-wait-gate={label}"]) == 1
    assert "only the operator or a live master" in capsys.readouterr().err
    assert controlled.store.config("sw").gates == {"watch": "off"}


@pytest.mark.feature("swarm-long-wait-mode-command")
def test_the_catalog_defaults_to_enforcement_without_registering_a_session_gate(
    controlled: test_long_wait.Rig,
) -> None:
    assert catalog.defaults()["long-wait"] == "enforce"
    assert "long-wait" not in entry.GATES
    controlled.gates = controlled.store.config("sw").gates
    controlled.wait(240, test_long_wait.TIME)
    controlled.run()
    assert controlled.waiting() and controlled.asked()
