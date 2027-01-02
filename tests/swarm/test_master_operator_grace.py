import json
from dataclasses import replace
from pathlib import Path
from typing import Any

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
    store, name = _handed_off_at(env, tmp_path, monkeypatch, 299_000)
    assert _due(store, name, True, 299_999).state == "working"
    assert _due(store, name, True, 300_000).state == "finished"
    assert [a.state for a in store.agents("sw")] == ["finished"]
    assert operator_grace.answer(store, "sw", store.agents("sw")[0]) == operator_grace.ENDED


@pytest.mark.feature("master-operator-grace-window")
def test_a_message_after_a_held_handoff_restarts_the_counter(env, tmp_path, monkeypatch):
    store, name = _handed_off_at(env, tmp_path, monkeypatch, 299_000)
    idle.prompted(store.redis, "sw", name, 299_500)
    assert _due(store, name, True, 599_499).state == "working"
    assert _due(store, name, True, 599_500).state == "finished"


@pytest.mark.feature("master-operator-grace-window")
def test_a_dead_master_with_a_held_handoff_is_ended_at_once(env, tmp_path, monkeypatch):
    store, name = _handed_off_at(env, tmp_path, monkeypatch, 299_000)
    assert _due(store, name, False, 299_001).state == "finished"


@pytest.mark.feature("held-handoff-completes-in-any-state")
def test_a_handoff_still_held_two_minutes_after_it_came_due_is_a_health_finding(
    env: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, name = _handed_off_at(env, tmp_path, monkeypatch, 299_000)
    store.put_agent("sw", replace(store.agents("sw")[0], state="starting"))
    assert operator_grace.findings(store, "sw", 419_999) == []
    (found,) = operator_grace.findings(store, "sw", 420_000)
    assert (found.kind, found.subject, found.measure) == ("held handoff", name, 2)
    assert "record state starting" in found.evidence
    idle.prompted(store.redis, "sw", name, 410_000)
    assert operator_grace.findings(store, "sw", 420_000) == []


@pytest.mark.feature("held-handoff-completes-in-any-state")
def test_a_handoff_held_for_its_unfinished_answer_is_no_finding(
    env: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, name = _handed_off_at(env, tmp_path, monkeypatch, 299_000)
    idle.beat(store.redis, "sw", name, idle.WORKING, 500_000)
    assert operator_grace.findings(store, "sw", 600_000) == []
    idle.answered(store.redis, "sw", name, 600_000)
    assert operator_grace.findings(store, "sw", 1_019_999) == []
    assert [f.subject for f in operator_grace.findings(store, "sw", 1_020_000)] == [name]


@pytest.mark.feature("held-handoff-completes-in-any-state")
def test_swarm_status_shows_a_handoff_held_past_its_time(
    env: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.swarm import status

    _handed_off_at(env, tmp_path, monkeypatch, 299_000)
    monkeypatch.setattr(cli, "now_ms", lambda: 480_000)
    monkeypatch.setattr(status, "now_ms", lambda: 480_000)
    monkeypatch.setattr(cli.activity, "default_root", lambda: tmp_path)
    capsys.readouterr()
    run("sw", "status")
    assert "held handoff 1" in capsys.readouterr().out


@pytest.mark.feature("master-operator-grace-window")
def test_the_running_answer_holds_the_master_until_it_ends_or_the_session_hangs(env):
    from hooks.context import swarm_heartbeat

    store, _, _ = env
    run("sw", "create", "--repo", "/repo")
    environ = {"AGENTIHOOKS_SWARM": "sw", "AGENTIHOOKS_AGENT_NAME": NAME}
    swarm_heartbeat.heard("where are we?", environ=environ, redis=store.redis, now_ms=1_000)
    swarm_heartbeat.beat(idle.WORKING, environ=environ, redis=store.redis, now_ms=900_000)
    assert operator_grace.held(store.redis, "sw", NAME, 1_499_999)
    assert not operator_grace.held(store.redis, "sw", NAME, 1_500_000)
    swarm_heartbeat.beat(idle.IDLE, environ=environ, redis=store.redis, now_ms=910_000)
    swarm_heartbeat.beat(idle.WORKING, environ=environ, redis=store.redis, now_ms=920_000)
    swarm_heartbeat.beat(idle.IDLE, environ=environ, redis=store.redis, now_ms=930_000)
    assert operator_grace.held(store.redis, "sw", NAME, 1_209_999)
    assert not operator_grace.held(store.redis, "sw", NAME, 1_210_000)


@pytest.mark.feature("master-hold-counts-from-its-answer")
def test_a_held_handoff_names_one_time() -> None:
    assert [word for word in operator_grace.HELD[1].split() if word.isdigit()] == ["300"]
    assert "Remote Control" not in operator_grace.HELD[1]


@pytest.mark.feature("master-operator-grace-window")
def test_a_replacing_master_and_an_exit_are_refused_while_the_operator_talks(env, monkeypatch, capsys):
    store, rt = _talking(env, monkeypatch)
    monkeypatch.setattr(cli.master_launch, "_on_master_hive", lambda *_: None)
    assert run("sw", "master", "up", "--replace") == 1
    assert run("sw", "--as", NAME, "exit") == 1
    assert capsys.readouterr().err.count(f"{NAME} stays in its seat") == 2
    assert [a.name for a in store.agents("sw")] == [NAME]
    assert (rt.killed, rt.reaped, rt.masters) == ([], [], [])


@pytest.mark.feature("master-operator-grace-window")
def test_a_close_the_master_runs_leaves_it_to_answer_the_operator(env, monkeypatch, tmp_path):
    store, rt = _talking(env, monkeypatch)
    _, ledger, _ = env
    ledger.summarize = ledger.mark_closed = lambda *_: None
    monkeypatch.setattr(cli.snapshot, "path", lambda slug: tmp_path / slug / "snapshot.json")
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", NAME)
    assert run("sw", "close", "--note", "Done.") == 0
    assert ([a.name for a in store.agents("sw")], rt.killed) == ([NAME], [])
    assert store.config("sw").state == "stopping"


@pytest.mark.feature("master-operator-grace-window")
def test_a_stopping_swarm_and_a_failed_launch_leave_the_master_the_operator_talks_to(env, monkeypatch):
    from scripts.swarm import master_retire
    from scripts.tick.steps import observe

    store, rt = _talking(env, monkeypatch)
    master = store.agents("sw")[0]
    held = master_retire.hold(store, "sw", master, "the swarm is stopping", True, 299_000)
    assert held == f"holding {NAME} in its seat: {operator_grace.TALKING}"
    assert not observe._retire_launch("sw", store, rt, master, 299_000)
    assert rt.killed == []


@pytest.mark.feature("master-operator-grace-window")
def test_a_handed_off_master_the_operator_talks_to_is_no_outage(env, monkeypatch):
    from types import SimpleNamespace

    from scripts.swarm import master_critical, tick_master
    from scripts.swarm.health import night_watch

    store, rt = _talking(env, monkeypatch)
    store.put_agent("sw", replace(store.agents("sw")[0], state="finished"))
    assert operator_grace.seats(store, "sw", rt.live, 299_000) == {"master@sw": NAME}
    assert "talks to it" in master_critical._cleared_by(store, None, "sw", rt.live, 299_000)
    watch = SimpleNamespace(runtime=rt, store=store, slug="sw", now_ms=299_000, doc={})
    assert night_watch._seat_held(watch)
    watch.now_ms = 300_000
    assert not night_watch._seat_held(watch)
    bound = tick_master._bound(store, "sw", rt, {}, 299_000)
    assert bound is not None and bound.name == NAME
    assert tick_master._bound(store, "sw", rt, {}, 300_000) is None
    rt.live.clear()
    assert tick_master._bound(store, "sw", rt, {}, 299_000) is None


NAME = "master@a1b2c3-0001"


def _talking(env, monkeypatch):
    store, _, rt = env
    run("sw", "create", "--repo", "/repo")
    store.put_agent("sw", AgentRecord(NAME, "master", "master", harness="claude", seat="master@sw", started_at=1))
    store.seats.occupy("master@sw", NAME, 1)
    rt.live.add(NAME)
    idle.prompted(store.redis, "sw", NAME, 0)
    monkeypatch.setattr(cli, "now_ms", lambda: 299_000)
    return store, rt


def _handed_off_at(env, tmp_path, monkeypatch, at):
    store, _ = _talking(env, monkeypatch)
    monkeypatch.setattr(cli, "now_ms", lambda: at)
    doc = _handoff_doc(tmp_path, intent="Continue as master.")
    assert run("sw", "--as", NAME, "handoff", str(doc)) == 0
    assert [a.state for a in store.agents("sw")] == ["working"]
    return store, NAME


def _due(store, name, live, at):
    agent = next(a for a in store.agents("sw") if a.name == name)
    return operator_grace.due(store, "sw", agent, live, at)


@pytest.mark.feature("master-grace-compaction-withdrawal")
def test_a_real_compaction_withdraws_a_handoff_asked_for_the_context_limit(
    env: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, name = _handed_off_at(env, tmp_path, monkeypatch, 299_000)
    monkeypatch.setattr("scripts.swarm.store.connect", lambda *_a, **_k: store)
    notice = operator_grace.note_compaction("sw", name, 299_500)
    assert notice is not None and "stay" in notice and "limit counts again" in notice
    assert _due(store, name, True, 300_000).state == "working"


@pytest.mark.feature("master-grace-compaction-withdrawal")
def test_a_compaction_never_withdraws_a_handoff_the_operator_ordered(
    env: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, rt = _talking(env, monkeypatch)
    doc = _handoff_doc(tmp_path, intent="Continue as master.")
    assert run("sw", "--as", NAME, "handoff", str(doc), "--reason", "operator") == 0
    monkeypatch.setattr("scripts.swarm.store.connect", lambda *_a, **_k: store)
    assert operator_grace.note_compaction("sw", NAME, 299_500) is None
    assert _due(store, NAME, True, 300_000).state == "finished"


@pytest.mark.feature("master-grace-compaction-withdrawal")
def test_a_compaction_never_withdraws_a_handoff_asked_for_quota(
    env: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, rt = _talking(env, monkeypatch)
    doc = _handoff_doc(tmp_path, intent="Continue as master.")
    assert run("sw", "--as", NAME, "handoff", str(doc), "--reason", "quota") == 0
    monkeypatch.setattr("scripts.swarm.store.connect", lambda *_a, **_k: store)
    assert operator_grace.note_compaction("sw", NAME, 299_500) is None
    assert _due(store, NAME, True, 300_000).state == "finished"


@pytest.mark.feature("master-grace-compaction-withdrawal")
def test_note_compaction_answers_none_when_the_store_cannot_be_reached(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm.store import Unreachable

    monkeypatch.setattr("scripts.swarm.store.connect", lambda *_a, **_k: (_ for _ in ()).throw(Unreachable("down")))
    assert operator_grace.note_compaction("sw", NAME, 1) is None


@pytest.mark.feature("master-grace-compaction-withdrawal")
def test_a_compaction_does_not_take_back_a_handoff_whose_successor_already_sits(
    env: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, name = _handed_off_at(env, tmp_path, monkeypatch, 299_000)
    store.redis.set(operator_grace._key(store, "sw", name, operator_grace.COMPACTED), 299_500)
    original = next(a for a in store.agents("sw") if a.name == name)
    successor = replace(original, name="master@a1b2c3-0002")
    store.put_agent("sw", replace(original, state="finished"))
    store.put_agent("sw", successor)
    assert operator_grace.withdrawn(store, "sw", next(a for a in store.agents("sw") if a.name == name)) is False


@pytest.mark.feature("master-grace-compaction-word-wins")
def test_an_ordered_handoff_stays_ordered_after_a_compaction(
    env: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, name = _handed_off_at(env, tmp_path, monkeypatch, 299_000)
    idle.order(store.redis, "sw", name, (299_100, idle.HANDOFF))
    monkeypatch.setattr("scripts.swarm.store.connect", lambda *_a, **_k: store)
    assert operator_grace.note_compaction("sw", name, 299_500) is None
    assert _due(store, name, True, 300_000).state == "finished"


@pytest.mark.feature("master-grace-compaction-word-wins")
def test_a_compaction_withdrawn_handoff_counts_again_once_he_orders_it(
    env: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, name = _handed_off_at(env, tmp_path, monkeypatch, 299_000)
    monkeypatch.setattr("scripts.swarm.store.connect", lambda *_a, **_k: store)
    assert operator_grace.note_compaction("sw", name, 299_500) is not None
    assert _due(store, name, True, 300_000).state == "working"
    idle.order(store.redis, "sw", name, (300_100, idle.HANDOFF))
    assert _due(store, name, True, 300_200).state == "finished"
