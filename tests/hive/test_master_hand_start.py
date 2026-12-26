"""A front door master whose launch never finished its record gets it completed by the hive that runs its session."""

from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

pytestmark = pytest.mark.unit
HIVE, PANE, PID, STARTED = "root", "wD4:p7Z", 4242, 1000
FACTS = {
    "harness": "claude",
    "home": "/homes/master",
    "profile": "master",
    "model": "opus",
    "effort": "xhigh",
    "account": "team",
    "hooks": True,
}


@pytest.fixture
def rig(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> SimpleNamespace:
    double: Any = import_module("tests.store_double")
    process: Any = import_module("hooks.proc")
    terminate_agent: Any = import_module("scripts.terminate_agent")
    live_binding: Any = import_module("scripts.swarm.live_binding")
    take_master: Any = import_module("scripts.swarm.take_master")
    pane: Any = import_module("scripts.swarm.pane")
    swarm: Any = import_module("scripts.swarm.store")

    monkeypatch.setenv("SWARM_HIVE_ID", HIVE)
    store = swarm.RedisStore(double.StoreDouble())
    store.create(swarm.SwarmConfig("fixture", "agentihooks", 1, 0))
    name = store.next_name("fixture", "master")
    master = swarm.AgentRecord(name, "master", "master", started_at=STARTED, state="starting", seat="master@fixture")
    store.put_agent("fixture", master)
    store.seats.occupy(master.seat, name, STARTED)

    running = process.Process(PID, 1, PID, PID, 100, "S", "claude", ("claude",))
    sessions = [terminate_agent.Session("conversation", "claude", name, running, "/repo", "alive")]
    monkeypatch.setattr(terminate_agent, "sessions", lambda *_args, **_kwargs: list(sessions))
    monkeypatch.setattr(live_binding, "read", lambda *_args, **_kwargs: dict(FACTS))
    monkeypatch.setattr(take_master.process, "local_namespace", lambda: "boot/pidns")
    monkeypatch.setattr(take_master, "processes", lambda: {PID: running})
    monkeypatch.setattr(take_master, "PROC", tmp_path)
    herdr = Mock()
    herdr.live_names.return_value = {name}
    herdr.conversations.return_value = {"wD4:p1": "other", PANE: "conversation"}
    herdr.observe.return_value = pane.PaneObservation("working")
    herdr.bindings.return_value = {}
    return SimpleNamespace(store=store, master=master, herdr=herdr, sessions=sessions)


def _beat(rig: SimpleNamespace, at: int = STARTED + 1) -> None:
    idle: Any = import_module("scripts.swarm.idle")
    idle.beat(rig.store.redis, "fixture", rig.master.name, "working", at)


def _report(rig: SimpleNamespace) -> dict[str, Any]:
    daemon: Any = import_module("scripts.hive.daemon")
    return daemon.execution_report(rig.store.redis, HIVE, rig.herdr)


def _record(rig: SimpleNamespace) -> Any:
    return next(agent for agent in rig.store.agents("fixture") if agent.name == rig.master.name)


@pytest.mark.parametrize("state", ["starting", "working"])
@pytest.mark.feature("hand-started-master-record-completed")
def test_a_live_master_with_a_bare_record_is_completed_in_one_heartbeat(rig: SimpleNamespace, state: str) -> None:
    from dataclasses import replace

    slave_seats: Any = import_module("scripts.swarm_v2.slave_seats")
    rig.store.put_agent("fixture", replace(rig.master, state=state))
    _beat(rig)
    report = _report(rig)

    found = _record(rig)
    assert (found.state, found.harness, found.model, found.effort) == ("working", "claude", "opus", "xhigh")
    assert (found.hive, found.pane_id, found.profile, found.account) == (HIVE, PANE, "master", "team")
    assert (found.conversation_id, found.launched_at) == ("conversation", STARTED)
    assert (found.runtime_target["host_id"], found.runtime_target["pid"]) == (HIVE, PID)
    assert report["executions"][found.execution_id]["name"] == found.name
    assert slave_seats._paired(rig.store, "fixture", {found.seat: found.name}) == {"master": found}


@pytest.mark.feature("hand-started-master-record-completed")
def test_a_value_the_record_already_holds_is_kept(rig: SimpleNamespace) -> None:
    from dataclasses import replace

    rig.store.put_agent("fixture", replace(rig.master, harness="claude", model="fable", effort="high"))
    _beat(rig)
    _report(rig)
    found = _record(rig)
    assert (found.model, found.effort, found.account, found.pane_id) == ("fable", "high", "team", PANE)


@pytest.mark.feature("hand-started-master-record-completed")
def test_a_pane_herdr_knows_only_by_the_masters_name_is_recorded(rig: SimpleNamespace) -> None:
    rig.herdr.conversations.return_value = None
    rig.herdr.recover.return_value = SimpleNamespace(pane_id="wD4:p9")
    _beat(rig)
    _report(rig)
    assert _record(rig).pane_id == "wD4:p9"


@pytest.mark.feature("hand-started-master-record-completed")
def test_a_launch_still_running_keeps_its_own_record(rig: SimpleNamespace) -> None:
    master_lock: Any = import_module("scripts.swarm.master_lock")
    _beat(rig)
    with master_lock.held(rig.store, "fixture", "master up"):
        _report(rig)
        assert _record(rig) == rig.master
    _report(rig)
    assert _record(rig).state == "working"


@pytest.mark.parametrize("missing", ["beat", "session", "seat", "pane"])
@pytest.mark.feature("hand-started-master-record-completed")
def test_a_master_not_proven_live_in_its_seat_is_left_alone(rig: SimpleNamespace, missing: str) -> None:
    _beat(rig, STARTED - 1 if missing == "beat" else STARTED + 1)
    if missing == "session":
        rig.sessions.clear()
    if missing == "seat":
        rig.store.seats.occupy(rig.master.seat, rig.store.next_name("fixture", "master"), STARTED + 1)
    if missing == "pane":
        rig.herdr.conversations.return_value = {}
        rig.herdr.recover.return_value = SimpleNamespace(pane_id="")
    _report(rig)
    assert _record(rig) == rig.master


@pytest.mark.feature("hand-started-master-record-completed")
def test_a_refused_binding_never_stops_the_heartbeat(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    take_master: Any = import_module("scripts.swarm.take_master")
    monkeypatch.setattr(take_master, "processes", dict)
    _beat(rig)
    assert _report(rig)["names"] == [rig.master.name]
    assert _record(rig) == rig.master
    assert f"could not complete the record of {rig.master.name}" in capsys.readouterr().err


@pytest.mark.feature("hand-started-master-record-completed")
def test_a_launched_master_with_no_execution_is_bound_and_keeps_its_launch_time(rig: SimpleNamespace) -> None:
    from dataclasses import replace

    slave_seats: Any = import_module("scripts.swarm_v2.slave_seats")
    placed = replace(rig.master, state="working", launched_at=STARTED + 5, harness="claude", pane_id=PANE)
    rig.store.put_agent("fixture", placed)
    _beat(rig, STARTED + 6)
    report = _report(rig)

    found = _record(rig)
    assert (found.hive, found.pane_id, found.launched_at) == (HIVE, PANE, STARTED + 5)
    assert (found.runtime_target["host_id"], found.runtime_target["pid"]) == (HIVE, PID)
    assert report["executions"][found.execution_id]["name"] == found.name
    assert slave_seats._paired(rig.store, "fixture", {found.seat: found.name}) == {"master": found}


@pytest.mark.feature("hand-started-master-record-completed")
def test_a_record_that_holds_an_execution_is_not_rewritten(rig: SimpleNamespace) -> None:
    from dataclasses import replace

    started = rig.store.start_execution("fixture", replace(rig.master, launched_at=STARTED + 5, harness="claude"))
    _beat(rig, STARTED + 6)
    _report(rig)
    assert _record(rig) == started


@pytest.mark.feature("hand-started-master-record-completed")
def test_a_master_finished_while_its_record_is_read_is_not_revived(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dataclasses import replace

    live_binding: Any = import_module("scripts.swarm.live_binding")
    finished = replace(rig.master, state="finished")

    def read(*_args: object, **_kwargs: object) -> dict[str, Any]:
        rig.store.put_agent("fixture", finished)
        return dict(FACTS)

    monkeypatch.setattr(live_binding, "read", read)
    _beat(rig)
    _report(rig)
    assert _record(rig) == finished
