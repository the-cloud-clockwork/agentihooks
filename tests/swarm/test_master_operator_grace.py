import json

import pytest

from scripts.swarm import cli, idle, operator_grace
from scripts.swarm.store import AgentRecord
from tests.swarm.test_cli import _handoff_doc, env, run

pytestmark = pytest.mark.unit
_fixture = env, run, _handoff_doc


@pytest.mark.feature("master-operator-grace-window")
def test_a_master_handoff_is_held_299_seconds_after_the_operator_messaged_it(env, tmp_path, monkeypatch, capsys):
    store, _, _ = env
    run("sw", "create", "--repo", "/repo")
    store.put_agent("sw", AgentRecord("master@a1b2c3-0001", "master", "master", seat="master@sw"))
    idle.prompted(store.redis, "sw", "master@a1b2c3-0001", 0)
    monkeypatch.setattr(cli, "now_ms", lambda: 299_000)
    doc = _handoff_doc(tmp_path, intent="Continue as master.")
    capsys.readouterr()
    assert run("sw", "--as", "master@a1b2c3-0001", "handoff", str(doc)) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["state"] == "handoff-held"
    assert store.handoff("sw", "master") == doc.read_text()
    assert [a.state for a in store.agents("sw")] == ["working"]


@pytest.mark.feature("master-operator-grace-window")
def test_a_master_handoff_proceeds_301_seconds_after_the_operator_messaged_it(env, tmp_path, monkeypatch, capsys):
    store, _, _ = env
    run("sw", "create", "--repo", "/repo")
    store.put_agent("sw", AgentRecord("master@a1b2c3-0001", "master", "master", seat="master@sw"))
    idle.prompted(store.redis, "sw", "master@a1b2c3-0001", 0)
    monkeypatch.setattr(cli, "now_ms", lambda: 301_000)
    doc = _handoff_doc(tmp_path, intent="Continue as master.")
    capsys.readouterr()
    assert run("sw", "--as", "master@a1b2c3-0001", "handoff", str(doc)) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["state"] == "handoff"
    assert [a.state for a in store.agents("sw")] == ["finished"]


@pytest.mark.feature("master-operator-grace-window")
def test_a_second_operator_message_restarts_the_masters_grace_window(env, tmp_path, monkeypatch):
    store, _, _ = env
    run("sw", "create", "--repo", "/repo")
    store.put_agent("sw", AgentRecord("master@a1b2c3-0001", "master", "master", seat="master@sw"))
    idle.prompted(store.redis, "sw", "master@a1b2c3-0001", 0)
    idle.prompted(store.redis, "sw", "master@a1b2c3-0001", 200_000)
    monkeypatch.setattr(cli, "now_ms", lambda: 499_000)
    doc = _handoff_doc(tmp_path, intent="Continue as master.")
    assert run("sw", "--as", "master@a1b2c3-0001", "handoff", str(doc)) == 0
    assert [a.state for a in store.agents("sw")] == ["working"]


@pytest.mark.feature("master-operator-grace-window")
def test_an_automated_prompt_never_restarts_the_masters_grace_window(env, tmp_path, monkeypatch):
    from hooks.context import swarm_heartbeat
    from scripts.swarm.tick import NUDGE

    store, _, _ = env
    run("sw", "create", "--repo", "/repo")
    store.put_agent("sw", AgentRecord("master@a1b2c3-0001", "master", "master", seat="master@sw"))
    idle.prompted(store.redis, "sw", "master@a1b2c3-0001", 0)
    environ = {"AGENTIHOOKS_SWARM": "sw", "AGENTIHOOKS_AGENT_NAME": "master@a1b2c3-0001"}
    swarm_heartbeat.heard(NUDGE.format(slug="sw"), environ=environ, redis=store.redis, now_ms=250_000)
    assert idle.last_prompt(store.redis, "sw", "master@a1b2c3-0001") == 0
    monkeypatch.setattr(cli, "now_ms", lambda: 301_000)
    doc = _handoff_doc(tmp_path, intent="Continue as master.")
    assert run("sw", "--as", "master@a1b2c3-0001", "handoff", str(doc)) == 0
    assert [a.state for a in store.agents("sw")] == ["finished"]


@pytest.mark.feature("master-operator-grace-window")
def test_a_held_master_handoff_completes_itself_once_the_grace_window_passes(env, tmp_path, monkeypatch):
    store, _, _ = env
    run("sw", "create", "--repo", "/repo")
    store.put_agent("sw", AgentRecord("master@a1b2c3-0001", "master", "master", seat="master@sw"))
    idle.prompted(store.redis, "sw", "master@a1b2c3-0001", 0)
    monkeypatch.setattr(cli, "now_ms", lambda: 299_000)
    doc = _handoff_doc(tmp_path, intent="Continue as master.")
    assert run("sw", "--as", "master@a1b2c3-0001", "handoff", str(doc)) == 0
    assert [a.state for a in store.agents("sw")] == ["working"]
    actions = operator_grace.finish_held_handoffs("sw", store, 301_000)
    assert [a.state for a in store.agents("sw")] == ["finished"]
    assert actions and "master@a1b2c3-0001" in actions[0]
    assert operator_grace.finish_held_handoffs("sw", store, 301_000) == []
