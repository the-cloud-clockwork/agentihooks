import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from tests.helpers import store_seed

pytestmark = pytest.mark.unit

HIVE = "remote"
PANE = "w1:p1"
CONVERSATION = "8c1f5a7e-3b9d-4c2e-9f61-0d4b2a7c5e13"
BINDING = {"profile": "engineer", "harness": "claude", "account": "account", "hooks": True}
CODEX_BINDING = {
    "harness": "codex",
    "profile": "engineer",
    "model": "gpt-6.1-sol",
    "effort": "xhigh",
    "account": "account",
    "hooks": True,
}


def _herdr(args):
    raise RuntimeError("the local herdr server holds no remote pane")


@pytest.fixture
def remote(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> SimpleNamespace:
    from scripts import terminate_agent
    from scripts.hive import registry, reports
    from scripts.swarm.runtime import HerdrRuntime
    from scripts.swarm.store import APP_SERVER_TRANSPORT, AgentRecord, RedisStore, SwarmConfig
    from tests.store_double import StoreDouble

    params = getattr(request, "param", {})
    monkeypatch.setenv("SWARM_HIVE_ID", "controller")
    monkeypatch.setattr(terminate_agent, "sessions", lambda *args, **kwargs: [])
    redis = StoreDouble()
    store = RedisStore(redis)
    store.create(SwarmConfig("fixture", "agentihooks", 1, 0))
    agent = store.start_execution(
        "fixture",
        AgentRecord(
            store.next_name("fixture", "eng"),
            "eng",
            "task",
            pane_id=PANE,
            seat="eng-1@fixture",
            harness=params.get("harness", "claude"),
            transport=APP_SERVER_TRANSPORT if params.get("harness") == "codex" else "",
            profile="engineer",
            account="account",
            started_at=params.get("started_at", 0),
            launched_at=params.get("launched_at", 0),
            hive=HIVE,
            runtime_target=params.get(
                "target",
                {
                    "host_id": HIVE,
                    "process_namespace": params.get("namespace", "theirs"),
                    "pid": 12,
                    "pid_start": 34,
                },
            ),
            profile_decision={"validation": {"pid": 12}},
        ),
    )
    store.put_agent("fixture", agent)
    redis.sadd(registry.INDEX, HIVE)
    runtime = HerdrRuntime(herdr=_herdr)
    runtime.hive = reports.Reports(redis)
    return SimpleNamespace(redis=redis, store=store, agent=agent, runtime=runtime, reports=reports)


def _publish(setup, **pane):
    entry = {
        "slug": "fixture",
        "name": setup.agent.name,
        "generation": setup.agent.generation,
        "reported": True,
        "binding": BINDING,
        "pane": {"state": "working", **pane},
    }
    report = {
        "names": [setup.agent.name],
        "panes": {PANE: CONVERSATION},
        "executions": {setup.agent.execution_id: entry},
    }
    setup.redis.set(setup.reports.key(HIVE), json.dumps(report), ex=45)


def test_remote_host_is_another_hive_than_this_one(remote):
    from scripts.swarm.store import AgentRecord

    assert remote.reports.host(remote.agent) == HIVE
    assert remote.reports.pane_key(remote.agent) == f"{HIVE}/{PANE}"
    here = replace(remote.agent, runtime_target={"host_id": "controller"})
    assert remote.reports.host(here) == ""
    assert remote.reports.pane_key(here) == PANE
    assert remote.reports.host(AgentRecord("local", "eng", "task", pane_id=PANE)) == ""
    assert remote.reports.host(replace(remote.agent, runtime_backend="kubernetes")) == ""


@pytest.mark.feature("work-folder-readers-and-launch-pointers")
def test_the_work_folder_host_is_the_host_target_else_the_hive_on_the_record(remote: SimpleNamespace) -> None:
    named = remote.reports.workspace_host
    assert named(replace(remote.agent, hive="elsewhere")) == HIVE
    assert named(replace(remote.agent, runtime_target={})) == HIVE
    assert named(replace(remote.agent, runtime_target={"pid": 12, "pid_start": 34})) == HIVE
    assert named(replace(remote.agent, runtime_target={}, hive="controller")) == ""
    assert named(replace(remote.agent, runtime_target={"host_id": "controller"}, hive="elsewhere")) == ""
    assert named(replace(remote.agent, runtime_target={}, hive="")) == ""
    assert named(replace(remote.agent, runtime_backend="kubernetes")) == HIVE


def test_a_remote_claude_worker_is_seen_live_from_its_hive_report(remote):
    _publish(remote, typed="half a line", provider_error="overloaded", provider_error_id="529")
    runtime, agent = remote.runtime, remote.agent
    assert agent.name in runtime.live_names()
    assert runtime.reported(agent) is True
    observed = runtime.observe(agent)
    assert observed.state == "working"
    assert observed.typed == "half a line"
    assert observed.provider_error == "overloaded"
    assert observed.provider_error_id == "529"
    assert runtime.status(agent) == "working"
    assert runtime.bindings([agent]) == {agent.name: BINDING}
    assert runtime.conversations() is None
    runtime.herdr = lambda args: {"agents": [{"pane_id": PANE, "agent_session": {"kind": "id", "value": "local"}}]}
    assert runtime.conversations() == {PANE: "local"}


def test_runtime_observes_a_remote_worker_its_hive_reports_gone_as_exited(remote: SimpleNamespace) -> None:
    _publish(remote)
    report = json.loads(remote.redis.get(remote.reports.key(HIVE)))
    report.update(pane_ids=[], process_namespace="theirs")
    remote.redis.set(remote.reports.key(HIVE), json.dumps(report))
    runtime, agent = remote.runtime, remote.agent
    assert remote.reports.Reports(remote.redis).gone(agent) is True
    assert runtime.observe(agent).state == "exited"
    assert runtime.status(agent) == "exited"


@pytest.mark.feature("swarm-reap-reads-hub-admitted-panes-from-their-hive")
@pytest.mark.parametrize("remote", [{"target": {}}], indirect=True)
def test_the_controller_reads_a_hub_admitted_workers_pane_from_the_hive_that_runs_it(
    remote: SimpleNamespace,
) -> None:
    from scripts.hive import daemon
    from scripts.swarm.pane import PaneObservation
    from scripts.swarm.store import AgentRecord

    elsewhere = remote.store.start_execution(
        "fixture",
        AgentRecord(remote.store.next_name("fixture", "eng"), "eng", "other", seat="eng-2@fixture", hive="other"),
    )
    remote.store.put_agent("fixture", elsewhere)
    herdr = Mock()
    herdr.live_names.return_value = {remote.agent.name}
    herdr.observe.return_value = PaneObservation("done")
    herdr.bindings.return_value = {}
    report = daemon.execution_report(remote.redis, HIVE, herdr)
    remote.redis.set(remote.reports.key(HIVE), json.dumps(report), ex=45)

    assert list(report["admitted"]) == [remote.agent.execution_id]
    assert report["admitted"][remote.agent.execution_id]["generation"] == remote.agent.generation
    assert report["executions"] == {}
    assert remote.runtime.observe(remote.agent).state == "done"


@pytest.mark.feature("swarm-reap-reads-hub-admitted-panes-from-their-hive")
@pytest.mark.parametrize("remote", [{"target": {}}], indirect=True)
def test_a_hub_admitted_pane_its_hive_reports_for_another_generation_reads_unknown(remote: SimpleNamespace) -> None:
    from dataclasses import asdict

    from scripts.swarm.pane import PaneObservation

    agent = remote.agent
    stale = {"generation": agent.generation - 1, "pane": asdict(PaneObservation("done"))}
    report = {"names": [agent.name], "executions": {}, "admitted": {agent.execution_id: stale}}
    remote.redis.set(remote.reports.key(HIVE), json.dumps(report), ex=45)

    assert remote.runtime.observe(agent).state == "unknown"


@pytest.mark.feature("swarm-reap-reads-hub-admitted-panes-from-their-hive")
@pytest.mark.parametrize("admitted", [None, {"exe-other": {"generation": 1, "pane": {"state": "done"}}}])
@pytest.mark.parametrize("remote", [{"target": {}}], indirect=True)
def test_a_hub_admitted_worker_its_hive_reports_no_pane_for_reads_unknown(
    remote: SimpleNamespace, admitted: dict[str, object] | None
) -> None:
    agent = remote.agent
    report: dict[str, object] = {"names": [agent.name], "executions": {}}
    if admitted is not None:
        report["admitted"] = admitted
    remote.redis.set(remote.reports.key(HIVE), json.dumps(report), ex=45)

    assert remote.runtime.observe(agent).state == "unknown"


@pytest.mark.feature("swarm-reap-reads-hub-admitted-panes-from-their-hive")
@pytest.mark.parametrize("target", [{}, {"host_id": "controller"}])
@pytest.mark.parametrize("remote", [{"target": {}}], indirect=True)
def test_a_hub_admitted_worker_on_this_hive_is_read_from_its_own_herdr(
    remote: SimpleNamespace, target: dict[str, str]
) -> None:
    from dataclasses import asdict

    from scripts.swarm.pane import PaneObservation

    agent = replace(remote.agent, hive="controller", runtime_target=target)
    entry = {"generation": agent.generation, "pane": asdict(PaneObservation("done"))}
    report = {"names": [agent.name], "executions": {}, "admitted": {agent.execution_id: entry}}
    remote.redis.set(remote.reports.key("controller"), json.dumps(report), ex=45)

    def herdr(args: list[str]) -> dict[str, object]:
        """Answer this hive's own herdr: the agent's pane is working and shows nothing."""
        if args[:2] == ["agent", "get"]:
            return {"agent": {"pane_id": PANE, "name": agent.name, "agent_status": "working"}}
        return {"text": ""}

    remote.runtime.herdr = herdr

    assert remote.runtime.observe(agent).state == "working"


@pytest.mark.feature("live-binding-reads-hub-admitted-bindings-from-their-hive")
@pytest.mark.parametrize("remote", [{"target": {}}], indirect=True)
def test_the_controller_reads_a_hub_admitted_codex_workers_binding_from_the_hive_that_runs_it(
    remote: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.hive import daemon
    from scripts.swarm import live_binding
    from scripts.swarm import runtime as runtime_module
    from scripts.swarm.pane import PaneObservation
    from scripts.swarm.store import APP_SERVER_TRANSPORT, AgentRecord

    codex = AgentRecord(
        remote.store.next_name("fixture", "eng"),
        "eng",
        "codex",
        seat="eng-2@fixture",
        harness="codex",
        profile="engineer",
        model="gpt-6.1-sol",
        effort="xhigh",
        account="account",
        hive=HIVE,
        transport=APP_SERVER_TRANSPORT,
    )
    agent = remote.store.start_execution("fixture", codex)
    remote.store.put_agent("fixture", agent)
    monkeypatch.setattr(runtime_module, "connect", lambda: remote.store)
    herdr = Mock()
    herdr.live_names.return_value = {agent.name}
    herdr.observe.return_value = PaneObservation("working")
    binding = {**CODEX_BINDING, "home": live_binding.assignment(agent)["home"]}
    herdr.bindings.return_value = {agent.name: {**binding, "rebound": 99}}
    report = daemon.execution_report(remote.redis, HIVE, herdr)
    remote.redis.set(remote.reports.key(HIVE), json.dumps(report), ex=45)

    assert report["admitted"][agent.execution_id].get("binding") == {**binding, "rebound": 99}
    assert sorted(found.name for found in herdr.bindings.call_args.args[0]) == sorted([remote.agent.name, agent.name])
    assert live_binding.managed(agent)
    facts = remote.runtime.bindings([agent])
    assert facts == {agent.name: binding}
    live_binding.record(remote.store, "fixture", agent, facts[agent.name], 1)
    stored = json.loads(remote.redis.hget(remote.store.key("fixture", "live-bindings"), agent.name))
    assert (stored["state"], stored["unobserved"]) == ("matching", {})


@pytest.mark.feature("live-binding-process-provenance")
@pytest.mark.parametrize("remote", [{"target": {}}], indirect=True)
def test_a_hub_admitted_workers_process_absence_keeps_the_hive_host_that_observed_it(
    remote: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.hive import daemon
    from scripts.swarm import live_binding
    from scripts.swarm import runtime as runtime_module
    from scripts.swarm.pane import PaneObservation
    from scripts.swarm.store import APP_SERVER_TRANSPORT, AgentRecord

    codex = AgentRecord(
        remote.store.next_name("fixture", "eng"),
        "eng",
        "codex",
        seat="eng-2@fixture",
        harness="codex",
        profile="engineer",
        account="account",
        hive=HIVE,
        transport=APP_SERVER_TRANSPORT,
    )
    agent = remote.store.start_execution("fixture", codex)
    remote.store.put_agent("fixture", agent)
    monkeypatch.setattr(runtime_module, "connect", lambda: remote.store)
    herdr = Mock()
    herdr.live_names.return_value = {agent.name}
    herdr.observe.return_value = PaneObservation("working")
    herdr.bindings.return_value = {agent.name: {"process": False}}
    monkeypatch.setattr("socket.gethostname", lambda: "hive-host")
    report = daemon.execution_report(remote.redis, HIVE, herdr)
    remote.redis.set(remote.reports.key(HIVE), json.dumps(report), ex=45)
    monkeypatch.setattr("socket.gethostname", lambda: "controller-host")

    facts = remote.runtime.bindings([agent])
    differences = live_binding.record(remote.store, "fixture", agent, facts[agent.name], 1)

    assert report["admitted"][agent.execution_id]["binding"] == {"process": False, "observer": "hive-host"}
    assert differences == {
        "process": {
            "expected": True,
            "actual": False,
            "observer": "hive-host",
            "owner": {"transport": APP_SERVER_TRANSPORT, "host": HIVE},
        }
    }


@pytest.mark.feature("live-binding-reads-hub-admitted-bindings-from-their-hive")
@pytest.mark.parametrize(
    "case",
    ["no report", "no admitted map", "another execution", "another generation", "no binding", "no hive reader"],
)
@pytest.mark.parametrize("remote", [{"target": {}}], indirect=True)
def test_a_hub_admitted_worker_its_hive_reports_no_binding_for_gets_no_facts_from_this_host(
    remote: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    from scripts.swarm import runtime as runtime_module
    from scripts.swarm.store import APP_SERVER_TRANSPORT

    def local() -> None:
        """Refuse the controller's own store, which only its local managed path reads."""
        raise AssertionError("the controller read a hub admitted worker's server from its own host")

    agent = replace(remote.agent, harness="codex", transport=APP_SERVER_TRANSPORT)
    monkeypatch.setattr(runtime_module, "connect", local)
    entry = {"generation": agent.generation, "pane": {"state": "working"}, "binding": CODEX_BINDING}
    unbound = {"generation": agent.generation, "pane": {"state": "working"}}
    published = {
        "no report": None,
        "no admitted map": {},
        "another execution": {"admitted": {"exe-other": entry}},
        "another generation": {"admitted": {agent.execution_id: {**entry, "generation": agent.generation - 1}}},
        "no binding": {"admitted": {agent.execution_id: unbound}},
        "no hive reader": {"admitted": {agent.execution_id: entry}},
    }[case]
    if published is not None:
        report = {"names": [agent.name], "executions": {}, **published}
        remote.redis.set(remote.reports.key(HIVE), json.dumps(report), ex=45)
    if case == "no hive reader":
        remote.runtime.hive = None

    assert remote.runtime.bindings([agent]) == {}


@pytest.mark.feature("live-binding-reads-hub-admitted-bindings-from-their-hive")
@pytest.mark.parametrize("remote", [{"target": {}}], indirect=True)
def test_a_hub_admitted_worker_without_an_app_server_keeps_the_controllers_session_read(
    remote: SimpleNamespace,
) -> None:
    agent = remote.agent
    entry = {"generation": agent.generation, "pane": {"state": "working"}, "binding": BINDING}
    report = {"names": [], "executions": {}, "admitted": {agent.execution_id: entry}}
    remote.redis.set(remote.reports.key(HIVE), json.dumps(report), ex=45)

    assert remote.runtime.bindings([agent]) == {agent.name: {"process": False}}


@pytest.mark.feature("live-binding-reads-hub-admitted-bindings-from-their-hive")
@pytest.mark.parametrize("remote", [{"target": {}}], indirect=True)
def test_an_app_server_worker_the_hub_admitted_to_this_hive_is_read_from_this_host(
    remote: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.swarm import runtime as runtime_module
    from scripts.swarm.store import APP_SERVER_TRANSPORT, AgentRecord

    connected = Mock(return_value=remote.store)
    monkeypatch.setattr(runtime_module, "connect", connected)
    codex = AgentRecord(
        remote.store.next_name("fixture", "eng"),
        "eng",
        "codex",
        seat="eng-2@fixture",
        harness="codex",
        hive="controller",
        transport=APP_SERVER_TRANSPORT,
    )
    agent = remote.store.start_execution("fixture", codex)
    entry = {"generation": agent.generation, "pane": {"state": "working"}, "binding": CODEX_BINDING}
    report = {"names": [agent.name], "executions": {}, "admitted": {agent.execution_id: entry}}
    remote.redis.set(remote.reports.key("controller"), json.dumps(report), ex=45)

    assert remote.runtime.bindings([agent]) == {agent.name: {"process": None}}
    assert connected.called


def test_the_tick_records_a_remote_conversation_when_the_local_listing_fails(remote):
    from scripts.swarm.store import AgentRecord
    from scripts.tick.steps import agents as agent_steps

    local = remote.store.start_execution(
        "fixture",
        AgentRecord(
            remote.store.next_name("fixture", "eng"),
            "eng",
            "other",
            pane_id="w1:p9",
            seat="eng-2@fixture",
            conversation_id="kept",
        ),
    )
    remote.store.put_agent("fixture", local)
    _publish(remote)
    assert remote.runtime.conversations() is None
    agent_steps._conversations("fixture", remote.store, remote.runtime)
    found = {a.name: a.conversation_id for a in remote.store.agents("fixture")}
    assert found == {remote.agent.name: CONVERSATION, local.name: "kept"}


def test_a_remote_worker_is_not_reaped_while_its_hive_reports_it(remote):
    from scripts.swarm import idle
    from scripts.tick.steps import agents as agent_steps

    _publish(remote)
    remote.store.claim("fixture", "task", remote.agent.name, 60000)
    rows = {"task": {"state": "claimed", "claimed_by": remote.agent.name}}
    now = remote.agent.started_at + 10**9
    idle.beat(remote.store.redis, "fixture", remote.agent.name, idle.WORKING, now)
    actions = agent_steps._reap("fixture", remote.store, Mock(), remote.runtime, rows, now)
    assert actions == []
    kept = remote.store.agents("fixture")
    assert [a.name for a in kept] == [remote.agent.name]
    assert kept[0].state == "working"
    assert remote.store.claimant("fixture", "task") == remote.agent.name


def test_a_lost_hive_marks_its_executions_unknown_not_dead(remote):
    from scripts.swarm.tick import SUSPECT
    from scripts.tick.steps import agents as agent_steps

    runtime, agent = remote.runtime, remote.agent
    assert agent.name not in runtime.live_names()
    assert runtime.observe(agent).state == "unknown"
    assert runtime.reported(agent) is False
    assert runtime.bindings([agent]) == {}
    remote.store.claim("fixture", "task", agent.name, 60000)
    rows = {"task": {"state": "claimed", "claimed_by": agent.name}}
    actions = agent_steps._reap("fixture", remote.store, Mock(), runtime, rows, agent.started_at + 10**9)
    assert actions == [f"suspect {agent.name}: its runtime did not answer"]
    kept = remote.store.agents("fixture")
    assert [(a.name, a.state) for a in kept] == [(agent.name, SUSPECT)]
    assert remote.store.claimant("fixture", "task") == agent.name


LOST = 10 * 60_000
QUIET = 60 * 60_000
NOW = 10**9


def _beat_hive(remote, age):
    from scripts.hive import registry

    if age is not None:
        remote.redis.hset(registry.key(HIVE), "heartbeat_at", 0 if age == "never" else NOW - age)


@pytest.mark.parametrize(
    ("age", "reporting", "lost"),
    [
        (LOST + 1, False, True),
        (NOW - 1, False, True),
        (LOST, False, False),
        (LOST + 1, True, False),
        ("never", False, False),
        (None, False, False),
    ],
)
def test_a_hive_is_lost_only_after_its_heartbeat_outlives_the_grace_window(remote, age, reporting, lost):
    _beat_hive(remote, age)
    if reporting:
        _publish(remote)
    assert remote.runtime.hive.lost(remote.agent, NOW, LOST) is lost
    here = replace(remote.agent, runtime_target={"host_id": "controller"})
    assert remote.runtime.hive.lost(here, NOW, LOST) is False


def test_an_unreadable_hive_record_holds_its_workers(remote):
    from scripts.hive import registry

    remote.redis.hset(registry.key(HIVE), "heartbeat_at", "garbled")
    assert remote.runtime.hive.lost(remote.agent, NOW, LOST) is False


@pytest.mark.parametrize(
    ("age", "beat", "until", "retired"),
    [
        (QUIET + 1, None, None, True),
        (QUIET + 1, LOST + 1, None, True),
        (QUIET + 1, LOST, None, False),
        (QUIET + 1, None, NOW, True),
        (QUIET + 1, None, NOW + 1, False),
        (QUIET, None, None, False),
        (LOST + 1, None, None, False),
        (None, None, None, False),
    ],
)
@pytest.mark.parametrize("placement", [True, False])
@pytest.mark.parametrize("state", ["claimed", "blocked"])
def test_tick_retires_workers_of_a_hive_that_stopped_reporting(remote, age, beat, until, retired, placement, state):
    from scripts.hive import scope
    from scripts.swarm import idle
    from scripts.swarm.tick import SUSPECT
    from scripts.tick.steps import agents as agent_steps

    remote.agent = replace(remote.agent, state=SUSPECT)
    remote.store.put_agent("fixture", remote.agent)
    _beat_hive(remote, age)
    if beat is not None:
        idle.beat(remote.redis, "fixture", remote.agent.name, idle.WORKING, NOW - beat)
    if until is not None:
        wait = {"until": until, "reason": "checks", "at": NOW - LOST}
        prefix = scope.readings(remote.redis, "fixture", remote.agent.name)
        remote.redis.set(idle.key("fixture", "wait", remote.agent.name, prefix), json.dumps(wait))
    remote.store.claim("fixture", "task", remote.agent.name, 60000)
    rows = {"task": {"state": state, "claimed_by": remote.agent.name}}
    ledger = Mock()
    ledger.update_task.return_value = {"state": "open", "claimed_by": ""}
    if not placement:
        remote.runtime.hive = None
    remote.runtime.retire = Mock(return_value=False)

    actions = agent_steps._reap("fixture", remote.store, ledger, remote.runtime, rows, NOW)

    reopened = ", task task reopened" if state == "claimed" else ""
    if retired:
        remote.runtime.retire.assert_not_called()
        assert remote.store.agents("fixture") == []
        assert remote.store.claimant("fixture", "task") is None
        assert remote.store.execution_registry.occupants("fixture")[remote.agent.seat].state == "ended"
        assert actions == [f"retired {remote.agent.name}: its hive stopped reporting{reopened}"]
    else:
        assert actions == ([] if reopened else [f"could not retire {remote.agent.name}, retrying next tick"])
        assert [(a.name, a.state) for a in remote.store.agents("fixture")] == [(remote.agent.name, SUSPECT)]
        assert remote.store.claimant("fixture", "task") == remote.agent.name


def _silent_pass(remote: SimpleNamespace, rows: dict[str, dict[str, str]], ledger: Mock) -> list[str]:
    from scripts.swarm import idle
    from scripts.tick.steps import agents as agent_steps

    _beat_hive(remote, LOST + 1)
    idle.beat(remote.redis, "fixture", remote.agent.name, idle.WORKING, NOW - LOST - 1)
    return agent_steps._reap("fixture", remote.store, ledger, remote.runtime, rows, NOW)


@pytest.mark.feature("tick-keeps-agents-of-a-silent-hive")
def test_a_worker_outlives_its_hive_going_silent_and_is_not_reaped_once_the_hive_lists_it_again(
    remote: SimpleNamespace,
) -> None:
    from scripts.hive.orders import Orders
    from scripts.swarm import idle, tick
    from scripts.swarm.tick import SUSPECT
    from scripts.tick.steps import agents as agent_steps

    agent, store, runtime = remote.agent, remote.store, remote.runtime
    store.claim("fixture", "task", agent.name, 60000)
    rows = {"task": {"state": "claimed", "claimed_by": agent.name}}
    runtime.retire = Mock(return_value=True)
    runtime.reap_name = Mock(return_value=True)
    parsed = tick.parse(agent.name)
    assert parsed is not None
    config = SimpleNamespace(code=parsed.code)

    silent = _silent_pass(remote, rows, Mock())

    assert silent == [f"suspect {agent.name}: its runtime did not answer"]
    assert [(a.name, a.state) for a in store.agents("fixture")] == [(agent.name, SUSPECT)]
    assert agent_steps._strays("fixture", config, store, runtime) == []

    _publish(remote)
    _beat_hive(remote, 0)
    later = NOW + 60_000
    idle.beat(remote.redis, "fixture", agent.name, idle.WORKING, later)
    back = agent_steps._reap("fixture", store, Mock(), runtime, rows, later)

    assert back == []
    assert agent.name in runtime.live_names()
    assert agent_steps._strays("fixture", config, store, runtime) == []
    assert [(a.name, a.state) for a in store.agents("fixture")] == [(agent.name, "working")]
    assert store.claimant("fixture", "task") == agent.name
    assert not store.names.entry(agent.name)["retired_at"]
    runtime.retire.assert_not_called()
    runtime.reap_name.assert_not_called()
    assert remote.redis.xlen(Orders(remote.redis).commands(HIVE)) == 0


@pytest.mark.feature("tick-keeps-agents-of-a-silent-hive")
def test_a_worker_its_silent_hive_reports_gone_on_return_is_still_retired(remote: SimpleNamespace) -> None:
    from scripts.tick.steps import agents as agent_steps

    agent, store = remote.agent, remote.store
    store.claim("fixture", "task", agent.name, 60000)
    rows = {"task": {"state": "claimed", "claimed_by": agent.name}}
    ledger = Mock()
    ledger.update_task.return_value = {"state": "open", "claimed_by": ""}
    remote.runtime.retire = Mock(return_value=True)
    _silent_pass(remote, rows, ledger)

    _publish(remote)
    report = json.loads(remote.redis.get(remote.reports.key(HIVE)))
    report.update(pane_ids=[], process_namespace="theirs")
    remote.redis.set(remote.reports.key(HIVE), json.dumps(report))
    _beat_hive(remote, 0)
    actions = agent_steps._reap("fixture", store, ledger, remote.runtime, rows, NOW + 60_000)

    assert actions == [f"retired {agent.name}: its hive pane is gone, task task reopened"]
    assert store.agents("fixture") == []
    assert store.names.entry(agent.name)["retired_at"]


@pytest.mark.parametrize(
    ("finished", "past_live", "beat_age", "action"),
    [
        (True, 1, LOST + 1, "retired"),
        (True, 1, 0, "retired"),
        (True, 0, LOST + 1, "retry"),
        (True, None, LOST + 1, "retry"),
        (False, 1, LOST + 1, "held"),
    ],
)
def test_tick_drops_a_finished_worker_once_its_hive_misses_the_live_window(
    remote, finished, past_live, beat_age, action
):
    from scripts.hive import registry
    from scripts.swarm import idle
    from scripts.swarm.tick import SUSPECT
    from scripts.tick.steps import agents as agent_steps

    remote.agent = replace(remote.agent, state="finished" if finished else SUSPECT)
    remote.store.put_agent("fixture", remote.agent)
    _beat_hive(remote, None if past_live is None else registry.LIVE_MS + past_live)
    idle.beat(remote.redis, "fixture", remote.agent.name, idle.WORKING, NOW - beat_age)
    remote.store.claim("fixture", "task", remote.agent.name, 60000)
    rows = {"task": {"state": "done" if finished else "claimed", "claimed_by": remote.agent.name}}
    remote.runtime.retire = Mock(return_value=False)

    actions = agent_steps._reap("fixture", remote.store, Mock(), remote.runtime, rows, NOW)

    expected = {
        "retired": [f"retired {remote.agent.name}: its hive stopped reporting"],
        "retry": [f"could not retire {remote.agent.name}, retrying next tick"],
        "held": [],
    }[action]
    assert actions == expected
    assert remote.runtime.retire.call_count == (1 if action == "retry" else 0)
    kept = [a.name for a in remote.store.agents("fixture")]
    assert kept == ([] if action == "retired" else [remote.agent.name])


def test_lost_hive_worker_leaves_a_task_awaiting_merge_in_pull_request(
    remote: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.swarm import ledger_events, ready
    from scripts.swarm.tick import SUSPECT
    from scripts.tick.steps import agents as agent_steps

    monkeypatch.setattr(ledger_events, "view", lambda url: SimpleNamespace(state="OPEN", queued=True))
    remote.agent = replace(remote.agent, state=SUSPECT)
    remote.store.put_agent("fixture", remote.agent)
    _beat_hive(remote, QUIET + 1)
    remote.store.claim("fixture", "task", remote.agent.name, 60000)
    pr_url = "https://github.com/o/r/pull/1"
    row = {"state": "pr", "claimed_by": remote.agent.name, "pr_url": pr_url, "awaiting": ready.AWAITING}
    rows = {"task": dict(row)}
    ledger = Mock()
    ledger.update_task.return_value = {"state": "open", "claimed_by": ""}
    remote.runtime.retire = Mock(return_value=False)

    actions = agent_steps._reap("fixture", remote.store, ledger, remote.runtime, rows, NOW)

    assert actions == [f"retired {remote.agent.name}: its hive stopped reporting"]
    remote.runtime.retire.assert_not_called()
    ledger.update_task.assert_not_called()
    assert rows["task"] == row
    assert remote.store.agents("fixture") == []


@pytest.mark.feature("swarm-tick-drop-lost-unqueued")
def test_lost_hive_worker_reopens_its_task_awaiting_merge_while_the_pull_request_is_unqueued(
    remote: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.swarm import ledger_events, ready, tick
    from scripts.swarm.tick import SUSPECT
    from scripts.tick.steps import agents as agent_steps

    monkeypatch.setattr(ledger_events, "view", lambda url: SimpleNamespace(state="OPEN", queued=False))
    remote.agent = replace(remote.agent, state=SUSPECT)
    remote.store.put_agent("fixture", remote.agent)
    _beat_hive(remote, QUIET + 1)
    remote.store.claim("fixture", "task", remote.agent.name, 60000)
    pr_url = "https://github.com/o/r/pull/1"
    ready.save(remote.store, "fixture", "task", {"url": pr_url, "agent": remote.agent.name})
    row = {"state": "pr", "claimed_by": remote.agent.name, "pr_url": pr_url, "awaiting": ready.AWAITING}
    rows = {"task": dict(row)}
    ledger = Mock()
    ledger.update_task.return_value = {"state": "open", "claimed_by": "", "awaiting": ""}
    remote.runtime.retire = Mock(return_value=False)

    actions = agent_steps._reap("fixture", remote.store, ledger, remote.runtime, rows, NOW)

    assert actions == [f"retired {remote.agent.name}: its hive stopped reporting, task task reopened"]
    ledger.update_task.assert_called_once_with(
        "fixture",
        "task",
        {"state": "open", "claimed_by": "", "awaiting": ""},
        if_state=tick.ACTIVE,
        if_match={"claimed_by": remote.agent.name, "claim_generation": 0},
    )
    assert ready.record(remote.store, "fixture", "task") is None
    assert (rows["task"]["state"], rows["task"]["pr_url"]) == ("open", pr_url)
    assert remote.store.agents("fixture") == []


@pytest.mark.parametrize(
    ("panes", "namespace", "retired"),
    [
        (["w9:p9"], "theirs", True),
        ([], "theirs", True),
        ([PANE], "restarted", True),
        ([PANE], "theirs", False),
        (None, "theirs", False),
        (None, "restarted", False),
    ],
)
@pytest.mark.parametrize("state", ["working", "suspect", "retiring"])
def test_tick_retires_only_hive_workers_proven_gone(remote, panes, namespace, retired, state):
    from scripts.swarm import idle
    from scripts.tick.steps import agents as agent_steps

    remote.agent = replace(remote.agent, state=state)
    remote.store.put_agent("fixture", remote.agent)
    _publish(remote, state="unknown")
    report = json.loads(remote.redis.get(remote.reports.key(HIVE)))
    report.update(pane_ids=panes, process_namespace=namespace)
    remote.redis.set(remote.reports.key(HIVE), json.dumps(report))
    remote.store.claim("fixture", "task", remote.agent.name, 60000)
    rows = {"task": {"state": "claimed", "claimed_by": remote.agent.name}}
    now = remote.agent.started_at + 10**9
    idle.beat(remote.redis, "fixture", remote.agent.name, idle.WORKING, now - remote.reports.LOST_MS - 1)
    ledger = Mock()
    ledger.update_task.return_value = {"state": "open", "claimed_by": ""}
    remote.runtime.retire = Mock(side_effect=AssertionError("a gone pane needs no remote process command"))

    actions = agent_steps._reap("fixture", remote.store, ledger, remote.runtime, rows, now)

    if retired:
        assert remote.store.agents("fixture") == []
        assert remote.store.claimant("fixture", "task") is None
        assert remote.store.execution_registry.occupants("fixture")[remote.agent.seat].state == "ended"
        successor = remote.store.start_execution(
            "fixture",
            replace(
                remote.agent,
                name=remote.store.next_name("fixture", "eng"),
                execution_id="",
                generation=0,
                state="starting",
            ),
            remote.agent.execution_id,
        )
        assert remote.store.execution_registry.occupants("fixture")[remote.agent.seat].name == successor.name
        assert actions == [f"retired {remote.agent.name}: its hive pane is gone, task task reopened"]
    else:
        assert [agent.name for agent in remote.store.agents("fixture")] == [remote.agent.name]
        assert remote.store.claimant("fixture", "task") == remote.agent.name


@pytest.mark.parametrize("age", [0, 600_000])
def test_a_hive_placed_engineer_with_a_fresh_heartbeat_keeps_its_record_and_claim_without_a_reported_pane(
    remote: SimpleNamespace, age: int
) -> None:
    from scripts.swarm import idle
    from scripts.swarm.tick import LEASE_MS
    from scripts.tick.steps import agents as agent_steps

    _publish(remote, state="unknown")
    report = json.loads(remote.redis.get(remote.reports.key(HIVE)))
    report.update(pane_ids=[], process_namespace="theirs")
    remote.redis.set(remote.reports.key(HIVE), json.dumps(report))
    remote.store.claim("fixture", "task", remote.agent.name, 60000)
    rows = {"task": {"state": "claimed", "claimed_by": remote.agent.name}}
    now = remote.agent.started_at + 10**9
    idle.beat(remote.redis, "fixture", remote.agent.name, idle.WORKING, now - age)
    ledger = Mock()
    remote.runtime.retire = Mock(side_effect=AssertionError("a live hive worker is never retired"))

    actions = agent_steps._reap("fixture", remote.store, ledger, remote.runtime, rows, now)

    assert actions == []
    assert [agent.name for agent in remote.store.agents("fixture")] == [remote.agent.name]
    assert remote.store.claimant("fixture", "task") == remote.agent.name
    assert abs(remote.redis.pttl(remote.store.key("fixture", "claim", "task")) - LEASE_MS) < 5000
    ledger.update_task.assert_not_called()


def test_a_hive_placed_engineer_on_an_ended_task_is_retired_even_with_a_fresh_heartbeat(
    remote: SimpleNamespace,
) -> None:
    from scripts.swarm import idle
    from scripts.tick.steps import agents as agent_steps

    _publish(remote, state="unknown")
    report = json.loads(remote.redis.get(remote.reports.key(HIVE)))
    report.update(pane_ids=[], process_namespace="theirs")
    remote.redis.set(remote.reports.key(HIVE), json.dumps(report))
    now = remote.agent.started_at + 10**9
    idle.beat(remote.redis, "fixture", remote.agent.name, idle.WORKING, now)
    rows = {"task": {"state": "done", "done": True}}

    actions = agent_steps._reap("fixture", remote.store, Mock(), remote.runtime, rows, now)

    assert actions == [f"retired {remote.agent.name}: its hive pane is gone"]
    assert remote.store.agents("fixture") == []


@pytest.mark.parametrize(("age", "kept"), [(0, True), (600_000, True), (600_001, False)])
def test_verify_keeps_a_hive_placed_engineer_whose_heartbeat_is_fresh_when_its_binding_reads_no_process(
    remote: SimpleNamespace, age: int, kept: bool
) -> None:
    from scripts.swarm import idle
    from scripts.swarm import tick as tick_module

    remote.store.put_agent("fixture", replace(remote.agent, state="retiring"))
    remote.store.claim("fixture", "task", remote.agent.name, 60000)
    rows = {"task": {"state": "claimed", "claimed_by": remote.agent.name}}
    now = remote.agent.started_at + 10**9
    idle.beat(remote.redis, "fixture", remote.agent.name, idle.WORKING, now - age)
    runtime = SimpleNamespace(
        bindings=lambda agents: {agent.name: {"process": False} for agent in agents},
        live_names=lambda: set(),
        retire=Mock(return_value=False),
    )

    actions = tick_module._verify("fixture", remote.store, Mock(), runtime, rows, now)

    if kept:
        assert actions == []
        runtime.retire.assert_not_called()
        assert [(a.name, a.state) for a in remote.store.agents("fixture")] == [(remote.agent.name, "working")]
    else:
        runtime.retire.assert_called_once()
        assert actions == [f"could not retire {remote.agent.name} after mismatched process, retrying next tick"]
    assert remote.store.claimant("fixture", "task") == remote.agent.name


@pytest.mark.parametrize(
    ("lane", "target", "hive", "placed"),
    [
        ("eng", {"host_id": HIVE}, HIVE, True),
        ("ci", {"host_id": HIVE}, "", True),
        ("eng", {}, HIVE, True),
        ("eng", {}, "controller", False),
        ("eng", {}, "", False),
        ("eng", {"host_id": "controller"}, HIVE, False),
        ("master", {"host_id": HIVE}, HIVE, False),
        ("master", {}, HIVE, False),
    ],
)
def test_only_a_lane_agent_on_another_hive_with_a_fresh_heartbeat_counts_as_placed(
    remote: SimpleNamespace, lane: str, target: dict, hive: str, placed: bool
) -> None:
    from scripts.swarm import held_elsewhere, idle

    agent = replace(remote.agent, lane=lane, runtime_target=target, hive=hive)
    assert held_elsewhere.placed("fixture", remote.store, agent, 100) is False
    idle.beat(remote.redis, "fixture", agent.name, idle.WORKING, 100)
    assert held_elsewhere.placed("fixture", remote.store, agent, 100) is placed
    assert held_elsewhere.unseen("fixture", remote.store, agent, {"process": True}, 100) is False
    assert held_elsewhere.unseen("fixture", remote.store, agent, {}, 100) is False
    assert held_elsewhere.unseen("fixture", remote.store, agent, {"process": False}, 100) is placed
    assert [(a.name, a.lane, a.state) for a in remote.store.agents("fixture")] == [
        (remote.agent.name, "eng", "working")
    ]


def test_one_tick_releases_every_missing_hive_worker_and_keeps_each_action(remote):
    from scripts.tick.steps import agents as agent_steps

    second = remote.store.start_execution(
        "fixture",
        replace(
            remote.agent,
            name=remote.store.next_name("fixture", "eng"),
            task="second",
            seat="eng-2@fixture",
            execution_id="",
            generation=0,
        ),
    )
    remote.store.put_agent("fixture", second)
    _publish(remote, state="unknown")
    report = json.loads(remote.redis.get(remote.reports.key(HIVE)))
    report.update(pane_ids=[], process_namespace="theirs")
    remote.redis.set(remote.reports.key(HIVE), json.dumps(report))
    rows = {}
    for agent in (remote.agent, second):
        remote.store.claim("fixture", agent.task, agent.name, 60000)
        rows[agent.task] = {"state": "claimed", "claimed_by": agent.name}
    ledger = Mock()
    ledger.update_task.side_effect = lambda slug, task, patch, **kwargs: patch

    actions = agent_steps._reap("fixture", remote.store, ledger, remote.runtime, rows, 10**9)

    assert remote.store.agents("fixture") == []
    assert actions == [
        f"retired {remote.agent.name}: its hive pane is gone, task task reopened",
        f"retired {second.name}: its hive pane is gone, task second reopened",
    ]


def test_a_gone_hive_worker_refunds_its_parked_life_and_forgets_its_retire_request(remote):
    from scripts.swarm import master_retire
    from scripts.tick.steps import agents as agent_steps

    _publish(remote, state="unknown")
    report = json.loads(remote.redis.get(remote.reports.key(HIVE)))
    report.update(pane_ids=[], process_namespace="theirs")
    remote.redis.set(remote.reports.key(HIVE), json.dumps(report))
    remote.store.claim("fixture", "task", remote.agent.name, 60000)
    store_seed.count_claim(remote.store, "fixture", "task")
    requests = master_retire._key(remote.store, "fixture")
    remote.redis.hset(requests, remote.agent.name, json.dumps({"at": 0, "item": "missing"}))
    rows = {"task": {"state": "parked", "parked_on": ["dep"]}, "dep": {"state": "claimed"}}

    actions = agent_steps._reap("fixture", remote.store, Mock(), remote.runtime, rows, 10**9)

    assert actions == [f"retired {remote.agent.name}: its hive pane is gone"]
    assert remote.store.claims("fixture", "task") == 0
    assert remote.redis.hget(requests, remote.agent.name) is None


@pytest.mark.parametrize("handoff", [False, True])
def test_retiring_a_finished_hive_worker_records_its_inbox_exit(remote, handoff):
    from scripts.inbox.store import InboxStore
    from scripts.tick.steps import agents as agent_steps

    remote.agent = replace(remote.agent, state="finished")
    remote.store.put_agent("fixture", remote.agent)
    _publish(remote)
    if handoff:
        remote.store.put_handoff("fixture", "task", "continue the task")
    rows = {"task": {"state": "claimed" if handoff else "done", "claimed_by": remote.agent.name}}
    ledger = Mock()
    ledger.update_task.return_value = {"state": "open", "claimed_by": ""}
    remote.runtime.retire = Mock(return_value=True)

    actions = agent_steps._reap("fixture", remote.store, ledger, remote.runtime, rows, 10**9)

    assert actions == [f"retired {remote.agent.name}"]
    assert remote.store.agents("fixture") == []
    exit_record = InboxStore(remote.redis).seats.exit_of(remote.agent.name)
    assert exit_record["reason"] == "exited"
    assert exit_record["seat"] == (remote.agent.seat if handoff else "")


@pytest.mark.parametrize(
    ("state", "row", "said", "occupant"),
    [
        ("finished", {"state": "done", "claimed_by": "owner"}, "", "finished"),
        ("working", {"state": "claimed", "claimed_by": "owner"}, ", task task reopened", "ended"),
    ],
)
def test_the_tick_settles_a_worker_its_restarted_hive_reports_gone_without_hive_reports(
    remote, state, row, said, occupant
):
    from scripts.swarm import retire_watch
    from scripts.tick.steps import agents as agent_steps

    remote.agent = replace(remote.agent, state=state)
    remote.store.put_agent("fixture", remote.agent)
    _publish(remote, state="unknown")
    report = json.loads(remote.redis.get(remote.reports.key(HIVE)))
    report.update(started_at=1, observed_at=1)
    remote.redis.set(remote.reports.key(HIVE), json.dumps(report))
    remote.store.claim("fixture", "task", remote.agent.name, 60000)
    retire_watch.failed(remote.store, "fixture", remote.agent.name, {"process": 0, "refusal": "unsent"}, 0)
    rows = {"task": {**row, "claimed_by": remote.agent.name}}
    ledger = Mock()
    ledger.update_task.return_value = {"state": "open", "claimed_by": ""}
    remote.runtime.hive = None
    remote.runtime.retire = Mock(side_effect=AssertionError("a hive that reports the agent gone takes no retire"))

    actions = agent_steps._reap("fixture", remote.store, ledger, remote.runtime, rows, 10**9)

    assert actions == [f"retired {remote.agent.name}: its hive pane is gone{said}"]
    assert remote.store.agents("fixture") == []
    assert remote.store.execution_registry.occupants("fixture")[remote.agent.seat].state == occupant
    assert remote.store.claimant("fixture", "task") is None
    assert retire_watch.rows(remote.store, "fixture") == []


def test_the_tick_settles_a_worker_whose_hive_reports_its_pane_exited(remote):
    from scripts.tick.steps import agents as agent_steps

    _publish(remote, state="exited")
    assert remote.reports.Reports(remote.redis).gone(remote.agent) is False
    remote.store.claim("fixture", "task", remote.agent.name, 60000)
    rows = {"task": {"state": "done", "claimed_by": remote.agent.name}}
    remote.runtime.retire = Mock(side_effect=AssertionError("an exited hive pane takes no retire"))

    actions = agent_steps._reap("fixture", remote.store, Mock(), remote.runtime, rows, 10**9)

    assert actions == [f"retired {remote.agent.name}: its hive pane is gone"]
    assert remote.store.agents("fixture") == []


@pytest.mark.parametrize("listed", [[], [{"pane_id": PANE}], None])
def test_hive_report_distinguishes_an_empty_pane_listing_from_an_outage(remote, monkeypatch, listed):
    from scripts.hive import daemon
    from scripts.swarm.pane import PaneObservation
    from scripts.swarm_v2.runtime import process

    monkeypatch.setattr(process, "local_namespace", lambda: "pod-namespace")
    herdr = Mock()
    herdr.live_names.return_value = set()
    herdr.bindings.return_value = {}
    herdr.conversations.return_value = {}
    herdr.observe.return_value = PaneObservation("unknown")
    herdr.reported.return_value = False

    def listing(args):
        assert args == ["pane", "list"]
        if listed is None:
            raise RuntimeError("hive herdr cannot be read")
        return {"panes": listed}

    herdr.herdr.side_effect = listing
    report = daemon.execution_report(remote.redis, HIVE, herdr)

    assert report["pane_ids"] == (None if listed is None else [row["pane_id"] for row in listed])
    assert report["process_namespace"] == "pod-namespace"


@pytest.fixture(autouse=True)
def _plant_hive_launch_comparisons(monkeypatch: pytest.MonkeyPatch) -> None:
    import inspect
    import textwrap

    from scripts.hive import reports

    source = textwrap.dedent(inspect.getsource(reports.Reports.gone))
    assert source.count("if observed < launched:") == 1
    assert source.count('if report.get("started_at", 0) > launched:') == 1
    source = source.replace("if observed < launched:", "if observed <= launched:")
    source = source.replace('if report.get("started_at", 0) > launched:', 'if report.get("started_at", 0) >= launched:')
    namespace = vars(reports).copy()
    exec(compile(source, "<planted hive launch comparisons>", "exec"), namespace)
    monkeypatch.setattr(reports.Reports, "gone", namespace["gone"])


@pytest.mark.parametrize(
    ("remote", "stamp", "retired"),
    [
        ({"launched_at": 200}, 199, False),
        ({"launched_at": 200}, 200, True),
        ({"launched_at": 200}, 201, True),
        ({"started_at": 200}, 199, False),
        ({"started_at": 200}, 200, True),
        ({"started_at": 200}, 201, True),
        ({"launched_at": 1}, None, False),
        ({"started_at": 1}, None, False),
        ({"launched_at": 200}, 300, True),
        ({"started_at": 200}, 300, True),
    ],
    indirect=["remote"],
)
@pytest.mark.feature("hive-report-launch-boundaries")
def test_a_hive_snapshot_from_before_launch_cannot_retire_the_new_worker(
    remote: SimpleNamespace, stamp: int | None, retired: bool
) -> None:
    from scripts.tick.steps import agents as agent_steps

    agent = remote.agent
    _publish(remote, state="unknown")
    report = json.loads(remote.redis.get(remote.reports.key(HIVE)))
    report.update(pane_ids=[], process_namespace="restarted")
    if stamp is not None:
        report["observed_at"] = stamp
    remote.redis.set(remote.reports.key(HIVE), json.dumps(report))
    remote.store.claim("fixture", "task", agent.name, 60000)
    rows = {"task": {"state": "claimed", "claimed_by": agent.name}}

    ledger = Mock()
    ledger.update_task.return_value = {"state": "open", "claimed_by": ""}
    agent_steps._reap("fixture", remote.store, ledger, remote.runtime, rows, agent.started_at + 10**9)

    assert [found.name for found in remote.store.agents("fixture")] == ([] if retired else [agent.name])
    assert remote.store.claimant("fixture", "task") == (None if retired else agent.name)


def test_a_hive_reporting_a_dead_process_names_it_unbound(remote):
    _publish(remote)
    report = json.loads(remote.redis.get(remote.reports.key(HIVE)))
    report["executions"][remote.agent.execution_id]["binding"] = {"process": False}
    remote.redis.set(remote.reports.key(HIVE), json.dumps(report))
    assert remote.runtime.bindings([remote.agent]) == {remote.agent.name: {"process": False}}
    stale = replace(remote.agent, generation=remote.agent.generation + 1)
    assert remote.runtime.bindings([stale]) == {}
    assert remote.runtime.observe(stale).state == "unknown"


def test_retire_goes_through_a_hive_order(remote):
    from scripts.hive.orders import Ack, CommandOrder, Consumer, Orders
    from scripts.swarm_v2.runtime.base import LOCAL, Outcome, Status

    _publish(remote)
    runtime, agent = remote.runtime, remote.agent
    assert runtime.retire(agent) is False
    assert "hive remote" in runtime.refusal(agent)["refusal"]
    assert runtime.retire(agent) is False
    assert len(remote.redis.xrange(Orders(remote.redis).commands(HIVE))) == 1
    hive = Mock()
    hive.terminate.return_value = Outcome("terminate", Status.OK, LOCAL)
    assert Consumer(remote.redis, HIVE, hive).poll_commands() == 1
    retired = hive.terminate.call_args.args[0]
    assert (retired.execution_id, retired.runtime_target) == (agent.execution_id, agent.runtime_target)
    assert runtime.retire(agent) is True
    assert agent.name not in runtime.refusals
    order = CommandOrder(f"retire:{agent.execution_id}:{agent.generation}", "retire")
    assert Orders(remote.redis).command(HIVE, order) == Ack("done", agent.runtime_target)


@pytest.mark.feature("hive-command-freshness")
@pytest.mark.parametrize("remote", [{"target": {}}], indirect=True)
def test_retire_reaches_the_holder_of_an_unfinished_execution_without_a_host_target(remote: SimpleNamespace) -> None:
    from scripts.hive.orders import Consumer
    from scripts.swarm_v2.runtime.base import LOCAL, Outcome, Status

    _publish(remote)
    agent = remote.agent
    assert remote.runtime.remote(agent) == ""
    assert agent.state == "working"
    assert not remote.runtime.retire(agent)
    (sent,) = _sent(remote.redis)
    assert (sent["action"], sent["execution_id"], sent["generation"]) == (
        "retire",
        agent.execution_id,
        agent.generation,
    )
    hive = Mock()
    hive.terminate.return_value = Outcome("terminate", Status.OK, LOCAL)
    assert Consumer(remote.redis, HIVE, hive).poll_commands() == 1
    retired = hive.terminate.call_args.args[0]
    assert (retired.name, retired.execution_id, retired.generation) == (
        agent.name,
        agent.execution_id,
        agent.generation,
    )
    hive.herdr.reap_name.assert_not_called()
    assert remote.runtime.retire(agent)


@pytest.mark.feature("hive-command-freshness")
@pytest.mark.parametrize("replaced", [True, False])
def test_retire_of_a_legacy_record_only_reaches_the_listed_launch(remote: SimpleNamespace, replaced: bool) -> None:
    from scripts.hive.orders import Consumer
    from scripts.swarm.store import AgentRecord
    from scripts.swarm_v2.runtime.base import LOCAL, Outcome, Status

    agent = AgentRecord("master@abcdef-1234", "master", "master", seat="master@fixture", pane_id=PANE, started_at=15)
    remote.store.put_agent("fixture", agent)
    remote.agent = agent
    _publish(remote)
    assert not remote.runtime.retire(agent)
    (sent,) = _sent(remote.redis)
    assert (sent["action"], sent["pane_id"], sent["launched_at"]) == ("retire", PANE, 15)
    if replaced:
        remote.store.put_agent("fixture", replace(agent, started_at=16))
    hive = Mock()
    hive.terminate.return_value = Outcome("terminate", Status.OK, LOCAL)
    assert Consumer(remote.redis, HIVE, hive).poll_commands() == 1
    assert hive.terminate.call_count == (0 if replaced else 1)
    hive.herdr.reap_name.assert_not_called()
    assert remote.runtime.retire(agent) is not replaced


@pytest.mark.feature("hive-retire-absence")
@pytest.mark.parametrize("evidence", ["heartbeat", "member"])
@pytest.mark.parametrize("remote", [{"launched_at": 5_000}], indirect=True)
def test_unacknowledged_retire_settles_after_bounded_hive_absence_and_frees_the_seat(
    remote: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, evidence: str
) -> None:
    from scripts.hive import registry
    from scripts.hive.orders import Orders
    from scripts.swarm import capacity
    from scripts.swarm.cli import _retire_each

    runtime, agent = remote.runtime, remote.agent
    clock = [NOW]
    monkeypatch.setattr("scripts.swarm.runtime.time.time", lambda: clock[0] / 1000)
    runtime.end = Mock(side_effect=AssertionError("remote retirement never signals a local process"))
    _publish(remote)
    remote.store.claim("fixture", "task", agent.name, 60000)
    assert runtime.retire(agent) is False
    if evidence == "heartbeat":
        remote.redis.delete(remote.reports.key(HIVE))
        remote.redis.hset(registry.key(HIVE), "heartbeat_at", NOW - remote.reports.LOST_MS)
    else:
        remote.redis.set(
            remote.reports.key(HIVE),
            json.dumps({"names": ["another agent"], "observed_at": agent.launched_at + remote.reports.STARTUP_MS - 1}),
        )
    assert runtime.retire(agent) is False
    assert capacity._busy(remote.store.agents("fixture"))[agent.lane] == 1

    if evidence == "heartbeat":
        clock[0] += 1
    else:
        remote.redis.set(
            remote.reports.key(HIVE),
            json.dumps({"names": ["another agent"], "observed_at": agent.launched_at + remote.reports.STARTUP_MS}),
        )
    assert _retire_each(remote.store, "fixture", runtime, [agent]) == []
    assert remote.store.agents("fixture") == []
    assert remote.store.claimant("fixture", "task") is None
    assert capacity._busy(remote.store.agents("fixture"))[agent.lane] == 0
    assert agent.name not in runtime.refusals
    assert runtime.retire(agent) is True
    runtime.end.assert_not_called()
    assert len(remote.redis.xrange(Orders(remote.redis).commands(HIVE))) == 1


@pytest.mark.feature("hive-retire-absence")
def test_live_hive_acknowledgement_settles_retirement_and_frees_the_seat(remote: SimpleNamespace) -> None:
    from scripts.hive.orders import Consumer, Orders
    from scripts.swarm.cli import _retire_each
    from scripts.swarm_v2.runtime.base import LOCAL, Outcome, Status

    runtime, agent = remote.runtime, remote.agent
    runtime.end = Mock(side_effect=AssertionError("remote retirement never signals a local process"))
    _publish(remote)
    remote.store.claim("fixture", "task", agent.name, 60000)
    assert runtime.retire(agent) is False
    assert runtime.retire(agent) is False
    hive = Mock()
    hive.terminate.return_value = Outcome("terminate", Status.OK, LOCAL)
    assert Consumer(remote.redis, HIVE, hive).poll_commands() == 1
    hive.terminate.assert_called_once()
    assert _retire_each(remote.store, "fixture", runtime, [agent]) == []
    assert remote.store.agents("fixture") == []
    assert remote.store.claimant("fixture", "task") is None
    assert agent.name not in runtime.refusals
    runtime.end.assert_not_called()
    assert remote.redis.xrange(Orders(remote.redis).commands(HIVE)) == []


def test_local_runtime_terminates_a_remote_worker_by_order(remote):
    from scripts.hive.orders import Orders
    from scripts.swarm_v2.runtime.local import LocalHerdrRuntime

    _publish(remote)
    outcome = LocalHerdrRuntime(remote.runtime).terminate(remote.agent)
    assert not outcome.ok
    assert "hive remote" in outcome.detail
    ((_, fields),) = remote.redis.xrange(Orders(remote.redis).commands(HIVE))
    order = json.loads(fields["order"])
    assert (order["action"], order["execution_id"]) == ("retire", remote.agent.execution_id)


def test_a_failed_retire_is_ordered_again(remote):
    from scripts.hive.orders import Consumer, Orders
    from scripts.swarm_v2.runtime.base import LOCAL, Outcome, Status

    _publish(remote)
    runtime, agent = remote.runtime, remote.agent
    runtime.retire(agent)
    hive = Mock()
    hive.terminate.return_value = Outcome("terminate", Status.REFUSED, LOCAL, detail="process held")
    Consumer(remote.redis, HIVE, hive).poll_commands()
    assert runtime.retire(agent) is False
    assert "process held" in runtime.refusal(agent)["refusal"]
    assert runtime.retire(agent) is False
    assert len(remote.redis.xrange(Orders(remote.redis).commands(HIVE))) == 1


def test_a_nudge_reaches_the_remote_pane(remote, monkeypatch):
    from scripts.hive.orders import Consumer
    from scripts.swarm.delivery import marked
    from scripts.swarm.runtime import HerdrRuntime
    from scripts.swarm_v2.runtime.local import LocalHerdrRuntime

    _publish(remote)
    assert remote.runtime.nudge(remote.agent, "check your task") is None
    typed = []
    monkeypatch.setenv("SWARM_HIVE_ID", HIVE)
    hive = LocalHerdrRuntime(HerdrRuntime(herdr=lambda args: typed.append(args) or {}))
    assert Consumer(remote.redis, HIVE, hive).poll_commands() == 1
    assert typed == [["agent", "prompt", PANE, marked("check your task")]]


def test_a_nudge_to_a_lost_hive_is_refused(remote):
    from scripts.hive.orders import Orders

    assert "remote" in remote.runtime.nudge(remote.agent, "check your task")
    assert remote.redis.xrange(Orders(remote.redis).commands(HIVE)) == []


@pytest.mark.feature("swarm-nudges-hub-admitted-workers-through-their-hive")
@pytest.mark.parametrize("remote", [{"target": {}}], indirect=True)
def test_a_nudge_for_a_hub_admitted_worker_is_typed_into_its_pane_by_the_hive_that_runs_it(
    remote: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.hive.orders import Consumer
    from scripts.swarm.delivery import marked
    from scripts.swarm.runtime import HerdrRuntime
    from scripts.swarm_v2.runtime.local import LocalHerdrRuntime

    agent = remote.agent
    entry = {"generation": agent.generation, "pane": {"state": "idle"}}
    report = {"names": [agent.name], "executions": {}, "admitted": {agent.execution_id: entry}}
    remote.redis.set(remote.reports.key(HIVE), json.dumps(report), ex=45)

    assert remote.runtime.nudge(agent, "check your task") is None
    typed: list[list[str]] = []
    monkeypatch.setenv("SWARM_HIVE_ID", HIVE)
    hive = LocalHerdrRuntime(HerdrRuntime(herdr=lambda args: typed.append(args) or {}))
    assert Consumer(remote.redis, HIVE, hive).poll_commands() == 1
    assert typed == [["agent", "prompt", PANE, marked("check your task")]]


@pytest.mark.feature("swarm-nudges-hub-admitted-workers-through-their-hive")
@pytest.mark.parametrize("remote", [{"target": {}}], indirect=True)
def test_a_nudge_for_a_hub_admitted_worker_whose_hive_is_lost_is_refused_without_the_controller_herdr(
    remote: SimpleNamespace,
) -> None:
    from scripts.hive.orders import Orders

    remote.runtime.herdr = Mock(return_value={})
    assert remote.runtime.nudge(remote.agent, "check your task") == f"hive {HIVE} is not reporting"
    assert remote.redis.xrange(Orders(remote.redis).commands(HIVE)) == []
    remote.runtime.herdr.assert_not_called()


@pytest.mark.feature("swarm-nudges-hub-admitted-workers-through-their-hive")
@pytest.mark.parametrize(
    ("record_hive", "target", "accepted"),
    [
        (HIVE, {}, True),
        ("other", {}, False),
        (HIVE, {"host_id": HIVE}, True),
        ("other", {"host_id": HIVE}, True),
        (HIVE, {"host_id": "other"}, False),
        (HIVE, {"pid": 12, "pid_start": 34}, False),
    ],
)
def test_a_hive_takes_a_nudge_order_exactly_when_the_controller_sends_it_there(
    remote: SimpleNamespace, record_hive: str, target: dict[str, str | int], accepted: bool
) -> None:
    from scripts.hive.orders import FOREIGN, Consumer
    from scripts.swarm.runtime import _command
    from scripts.swarm.store import AgentRecord
    from scripts.swarm_v2.runtime.base import LOCAL, Outcome, Status

    agent = remote.store.start_execution(
        "fixture",
        AgentRecord(
            remote.store.next_name("fixture", "eng"),
            "eng",
            "other",
            pane_id=PANE,
            seat="eng-2@fixture",
            hive=record_hive,
            runtime_target=target,
        ),
    )
    assert ((remote.reports.host(agent) or remote.reports.admitted(agent)) == HIVE) is accepted
    runtime = Mock()
    runtime.command.return_value = Outcome("command", Status.OK, LOCAL)
    ack = Consumer(remote.redis, HIVE, runtime).command(_command("nudge", agent, "check your task"))
    assert (ack != FOREIGN) is accepted
    assert runtime.command.called is accepted


@pytest.mark.feature("swarm-nudges-hub-admitted-workers-through-their-hive")
def test_a_nudge_the_hive_cannot_type_answers_failed_with_the_runtime_reason(remote: SimpleNamespace) -> None:
    from scripts.hive.orders import FAILED, Ack, Consumer
    from scripts.swarm.runtime import _command
    from scripts.swarm_v2.runtime.base import LOCAL, Outcome, Status

    agent = remote.agent
    runtime = Mock()
    runtime.command.return_value = Outcome("command", Status.REFUSED, LOCAL, detail="pane gone")
    ack = Consumer(remote.redis, HIVE, runtime).command(_command("nudge", agent, "check your task"))
    assert ack == Ack(FAILED, agent.runtime_target, "pane gone")
    assert runtime.command.call_args.args[1] == "check your task"


def test_pane_naming_and_stray_reaping_are_hive_orders(remote: SimpleNamespace) -> None:
    from scripts.hive.orders import Consumer, Orders

    _publish(remote)
    runtime, agent = remote.runtime, remote.agent
    assert runtime.name_pane(agent) is False
    assert runtime.reap_name(agent.name) is False
    assert runtime.reap_name("engineer@nobody-0001") is True
    actions = [json.loads(f["order"])["action"] for _, f in remote.redis.xrange(Orders(remote.redis).commands(HIVE))]
    assert actions == ["name", "reap"]
    hive = Mock()
    hive.herdr.name_pane.return_value = True
    hive.herdr.reap_name.return_value = True
    assert Consumer(remote.redis, HIVE, hive).poll_commands() == 2
    assert hive.herdr.name_pane.call_args.args[0].execution_id == agent.execution_id
    hive.herdr.reap_name.assert_not_called()
    hive.terminate.assert_not_called()
    assert runtime.name_pane(agent) is True
    assert runtime.reap_name(agent.name) is False
    assert "recorded" in runtime.refusal(agent)["refusal"]
    assert not remote.redis.exists(
        Orders(remote.redis).command_receipt(HIVE, f"reap:{agent.name}:{agent.execution_id}:{agent.generation}")
    )
    assert runtime.reap_name(agent.name) is False
    assert len(remote.redis.xrange(Orders(remote.redis).commands(HIVE))) == 1


def test_a_failed_name_reap_does_not_answer_a_reap_of_the_same_name_for_a_new_execution(
    remote: SimpleNamespace,
) -> None:
    from scripts.hive.orders import Ack, Consumer, Orders
    from scripts.swarm_v2.runtime.base import LOCAL, Outcome, Status

    _publish(remote)
    runtime, agent = remote.runtime, remote.agent
    orders = Orders(remote.redis)
    stream = orders.commands(HIVE)
    assert runtime.reap_name(agent.name) is False
    hive = Mock()
    hive.terminate.return_value = Outcome("terminate", Status.OK, LOCAL)
    assert Consumer(remote.redis, HIVE, hive).poll_commands() == 1
    first = f"reap:{agent.name}:{agent.execution_id}:{agent.generation}"
    assert orders.command_ack(HIVE, first) == Ack("failed", {}, "recorded")
    remote.store.put_agent("fixture", replace(agent, state="ended"))
    next_launch = replace(agent, execution_id="", generation=0, runtime_target={**agent.runtime_target, "pid": 45})
    remote.agent = remote.store.start_execution("fixture", next_launch, agent.execution_id)
    remote.store.put_agent("fixture", replace(remote.agent, state="ended"))
    _publish(remote)
    assert runtime.reap_name(agent.name) is False
    assert len(remote.redis.xrange(stream)) == 1
    assert Consumer(remote.redis, HIVE, hive).poll_commands() == 1
    hive.herdr.reap_name.assert_not_called()
    hive.terminate.assert_called_once()
    assert hive.terminate.call_args.args[0].execution_id == remote.agent.execution_id
    assert runtime.reap_name(agent.name) is True


def test_a_hive_report_names_the_executions_it_runs_under_a_name(remote):
    _publish(remote)
    agent = remote.agent
    assert remote.reports.Reports(remote.redis).executions_of("silent-hive", agent.name) == []
    assert remote.runtime.hive.executions_of(HIVE, "engineer@nobody-0001") == []
    assert remote.runtime.hive.executions_of(HIVE, agent.name) == [f"{agent.execution_id}:{agent.generation}"]


def test_a_name_reap_keys_its_order_on_every_execution_the_hive_reports_under_the_name(remote):
    from scripts.hive.orders import Orders

    _publish(remote)
    report = json.loads(remote.redis.get(remote.reports.key(HIVE)))
    agent = remote.agent
    report["executions"]["execution-zero"] = {**report["executions"][agent.execution_id], "generation": 4}
    remote.redis.set(remote.reports.key(HIVE), json.dumps(report), ex=45)
    assert remote.runtime.reap_name(agent.name) is False
    ((_, fields),) = remote.redis.xrange(Orders(remote.redis).commands(HIVE))
    expected = ",".join(sorted([f"{agent.execution_id}:{agent.generation}", "execution-zero:4"]))
    assert json.loads(fields["order"])["id"] == f"reap:{agent.name}:{expected}"


def test_a_hive_refuses_a_command_for_an_execution_it_does_not_run(remote):
    from scripts.hive.orders import Ack, CommandOrder, Consumer, Orders

    orders = Orders(remote.redis)
    stale = CommandOrder(
        "nudge:stale", "nudge", "fixture", remote.agent.name, remote.agent.execution_id, remote.agent.generation + 1
    )
    foreign = replace(stale, id="nudge:foreign", generation=remote.agent.generation)
    missing = replace(stale, id="nudge:missing", execution_id="nothing")
    for order in (stale, foreign, missing):
        assert orders.command(HIVE if order is not foreign else "elsewhere", order) is None
    hive = Mock()
    Consumer(remote.redis, HIVE, hive).poll_commands()
    Consumer(remote.redis, "elsewhere", hive).poll_commands()
    for order, at in ((stale, HIVE), (foreign, "elsewhere"), (missing, HIVE)):
        ack = orders.command(at, order)
        assert ack == Ack("failed", {}, "identity")
    hive.command.assert_not_called()


def test_local_targets_keep_the_local_path(remote, monkeypatch):
    from scripts.swarm.store import AgentRecord

    local = AgentRecord("engineer@local-0001", "eng", "task", pane_id="w9:p9")
    calls = []
    remote.runtime.herdr = lambda args: calls.append(args) or {"agents": []}
    assert remote.runtime.nudge(local, "hello") is None
    assert calls[0][:3] == ["agent", "prompt", "w9:p9"]
    assert remote.runtime.observe(local).state == "unknown"
    remote.runtime.hive = None
    _publish(remote)
    assert remote.agent.name not in remote.runtime.live_names()
    assert remote.runtime.observe(remote.agent).state == "unknown"


def _hive_side(monkeypatch, namespace, table):
    from scripts.swarm.runtime import HerdrRuntime
    from scripts.swarm_v2.runtime.local import LocalHerdrRuntime

    monkeypatch.setenv("SWARM_HIVE_ID", HIVE)
    ended = []
    herdr = HerdrRuntime(herdr=lambda args: {})
    herdr.end = lambda name, pid, homes, start: (
        ended.append((name, pid, start)) or SimpleNamespace(refusal="", process=pid)
    )
    return LocalHerdrRuntime(herdr, namespace=lambda: namespace, table=lambda: table), ended


def test_the_hive_retires_the_recorded_process_identity(remote, monkeypatch):
    from scripts.hive.orders import Consumer

    _publish(remote)
    runtime, agent = remote.runtime, remote.agent
    assert runtime.retire(agent) is False
    hive, ended = _hive_side(monkeypatch, "theirs", {12: SimpleNamespace(pid=12, start_time=34)})
    Consumer(remote.redis, HIVE, hive).poll_commands()
    assert ended == [(agent.name, 12, 34)]
    monkeypatch.setenv("SWARM_HIVE_ID", "controller")
    assert runtime.retire(agent) is True


@pytest.mark.parametrize("remote", [{"namespace": "old-boot/pid:[1]"}], indirect=True)
def test_a_hive_restarted_since_launch_retires_without_signalling(remote, monkeypatch):
    from scripts.hive.orders import Ack, Consumer, Orders

    _publish(remote)
    runtime, agent = remote.runtime, remote.agent
    assert runtime.retire(agent) is False
    hive, ended = _hive_side(monkeypatch, "new-boot/pid:[1]", {12: SimpleNamespace(pid=12, start_time=34)})
    Consumer(remote.redis, HIVE, hive).poll_commands()
    assert ended == []
    monkeypatch.setenv("SWARM_HIVE_ID", "controller")
    assert Orders(remote.redis).command(HIVE, _retire_order(agent)) == Ack("done", agent.runtime_target)
    assert runtime.retire(agent) is True
    assert agent.name not in runtime.refusals


def test_a_runtime_without_hive_reports_never_acts_on_a_remote_worker_locally(remote):
    calls = []
    runtime, agent = remote.runtime, remote.agent
    runtime.hive = None
    runtime.herdr = lambda args: calls.append(args) or {}
    _publish(remote)
    assert runtime.retire(agent) is False
    assert runtime.refusals[agent.name] == {
        "process": 0,
        "refusal": f"no hive reports reach this runtime for hive {HIVE}",
    }
    assert runtime.nudge(agent, "hello") == f"hive {HIVE} is not reporting"
    assert runtime.name_pane(agent) is False
    assert runtime.observe(agent).state == "unknown"
    assert runtime.reported(agent) is False
    assert runtime.bindings([agent]) == {}
    assert calls == []


def test_a_failing_command_is_acknowledged_and_never_blocks_the_stream(remote):
    from scripts.hive.orders import Consumer, Orders

    _publish(remote)
    remote.runtime.retire(remote.agent)
    remote.runtime.nudge(remote.agent, "after")
    hive = Mock()
    hive.terminate.side_effect = RuntimeError("boom")
    assert Consumer(remote.redis, HIVE, hive).poll_commands() == 2
    assert remote.redis.xrange(Orders(remote.redis).commands(HIVE)) == []
    hive.command.assert_called_once()
    assert remote.runtime.retire(remote.agent) is False
    assert "error: RuntimeError" in remote.runtime.refusal(remote.agent)["refusal"]


def test_a_local_rebind_never_takes_a_remote_pane(remote):
    from scripts.swarm import tick
    from scripts.swarm.store import AgentRecord

    local = AgentRecord("engineer@local-0001", "eng", "task", conversation_id=CONVERSATION)
    runtime = Mock()
    runtime.conversations.return_value = {f"{HIVE}/{PANE}": CONVERSATION}
    assert tick._rebind("fixture", remote.store, runtime, local, 99) is None
    runtime.conversations.return_value = {"w9:p9": CONVERSATION}
    assert tick._rebind("fixture", remote.store, runtime, local, 99).pane_id == "w9:p9"


def test_a_lost_hive_keeps_its_workers_conversation_ids(remote):
    from scripts.tick.steps import agents as agent_steps

    agent = replace(remote.agent, conversation_id=CONVERSATION)
    remote.store.put_agent("fixture", agent)
    remote.runtime.herdr = lambda args: {"agents": []}
    agent_steps._conversations("fixture", remote.store, remote.runtime)
    assert remote.store.agents("fixture")[0].conversation_id == CONVERSATION
    _publish(remote)
    report = json.loads(remote.redis.get(remote.reports.key(HIVE)))
    report["panes"] = {PANE: "resumed"}
    remote.redis.set(remote.reports.key(HIVE), json.dumps(report))
    agent_steps._conversations("fixture", remote.store, remote.runtime)
    assert remote.store.agents("fixture")[0].conversation_id == "resumed"


def _retire_order(agent):
    from scripts.hive.orders import CommandOrder

    return CommandOrder(f"retire:{agent.execution_id}:{agent.generation}", "retire")


def _sent(redis):
    from scripts.hive.orders import Orders

    return [json.loads(fields["order"]) for _, fields in redis.xrange(Orders(redis).commands(HIVE))]


def test_report_and_receipt_keys_name_their_hive(remote):
    from scripts.hive import registry
    from scripts.hive.orders import Orders

    assert remote.reports.key(HIVE) == f"{registry.key(HIVE)}:executions"
    assert Orders(remote.redis).command_receipt(HIVE, "x") == f"{registry.key(HIVE)}:command:x"
    assert remote.runtime.hive.holder("engineer@nobody-0001") == ""
    assert remote.reports.host(replace(remote.agent, runtime_target={})) == ""


def test_an_execution_missing_from_a_live_report_reads_empty(remote):
    _publish(remote)
    assert remote.runtime.hive.execution(replace(remote.agent, execution_id="other")) == {}


def test_command_orders_carry_their_exact_identity(remote):
    _publish(remote)
    runtime, agent = remote.runtime, remote.agent
    waiting = "{} ordered on hive " + HIVE + ", waiting for its acknowledgement"
    runtime.retire(agent)
    assert runtime.refusals[agent.name] == {"process": 0, "refusal": waiting.format("retire")}
    runtime.name_pane(agent)
    assert runtime.refusals[agent.name] == {"process": 0, "refusal": waiting.format("name")}
    runtime.reap_name(agent.name)
    assert runtime.refusals[agent.name] == {"process": 0, "refusal": waiting.format("reap")}
    runtime.nudge(agent, "one")
    runtime.nudge(agent, "two")
    retire, name, reap, first, second = _sent(remote.redis)
    base = {
        "slug": "fixture",
        "name": agent.name,
        "execution_id": agent.execution_id,
        "generation": agent.generation,
        "text": "",
    }
    identity = f"{agent.execution_id}:{agent.generation}"
    assert retire == {**base, "id": f"retire:{identity}", "action": "retire"}
    assert name == {**base, "id": f"name:{identity}", "action": "name"}
    assert reap == {
        "id": f"reap:{agent.name}:{identity}",
        "action": "reap",
        "slug": "",
        "name": agent.name,
        "execution_id": "",
        "generation": 0,
        "text": "",
    }
    assert first["id"].startswith(f"nudge:{identity}:")
    assert first["id"] != second["id"]
    assert (first["text"], second["text"]) == ("one", "two")


def test_a_refused_retire_names_the_hive_and_its_reason(remote):
    from scripts.hive.orders import Ack, Consumer, Orders
    from scripts.swarm_v2.runtime.base import LOCAL, Outcome, Status

    _publish(remote)
    runtime, agent = remote.runtime, remote.agent
    runtime.retire(agent)
    hive = Mock()
    hive.terminate.return_value = Outcome("terminate", Status.REFUSED, LOCAL, detail="process held")
    Consumer(remote.redis, HIVE, hive).poll_commands()
    assert Orders(remote.redis).command(HIVE, _retire_order(agent)) == Ack(
        "failed", agent.runtime_target, "process held"
    )
    assert runtime.retire(agent) is False
    assert runtime.refusals[agent.name] == {"process": 0, "refusal": f"hive {HIVE} refused retire: process held"}


def test_the_hive_retires_with_the_task_scratch_homes(remote, monkeypatch):
    from scripts.hive.orders import Consumer
    from scripts.swarm import reaper
    from scripts.swarm_v2.runtime.base import LOCAL, Outcome, Status

    _publish(remote)
    asked = []
    monkeypatch.setattr(reaper, "scratch_homes", lambda slug, task: asked.append((slug, task)) or ["/scratch/home"])
    remote.runtime.retire(remote.agent)
    hive = Mock()
    hive.terminate.return_value = Outcome("terminate", Status.OK, LOCAL)
    Consumer(remote.redis, HIVE, hive).poll_commands()
    assert asked == [("fixture", "task")]
    assert hive.terminate.call_args.args[1] == ("/scratch/home",)


def test_hive_command_acknowledgements_are_exact(remote: SimpleNamespace) -> None:
    from scripts.hive.orders import Ack, CommandOrder, Consumer, Orders

    agent, orders = remote.agent, Orders(remote.redis)
    unknown = CommandOrder("explode", "explode", "fixture", agent.name, agent.execution_id, agent.generation)
    named = CommandOrder("name", "name", "fixture", agent.name, agent.execution_id, agent.generation)
    reaped = CommandOrder("reap", "reap", name=agent.name)
    failing = CommandOrder("fail", "retire", "fixture", agent.name, agent.execution_id, agent.generation)
    for order in (unknown, named, reaped, failing):
        orders.command(HIVE, order)
    hive = Mock()
    hive.herdr.name_pane.return_value = False
    hive.herdr.reap_name.return_value = True
    hive.terminate.side_effect = RuntimeError("boom")
    Consumer(remote.redis, HIVE, hive).poll_commands()
    assert orders.command(HIVE, unknown) == Ack("failed", {}, "unknown_action")
    assert orders.command(HIVE, named) == Ack("failed", {}, "refused")
    assert orders.command(HIVE, reaped) == Ack("failed", {}, "recorded")
    hive.herdr.reap_name.assert_not_called()
    assert orders.command(HIVE, failing) == Ack("failed", {}, "error: RuntimeError")


def test_the_hive_reads_commands_in_batches_and_skips_bad_and_answered_entries(remote):
    from dataclasses import asdict

    from scripts.hive.orders import CommandOrder, Consumer, Orders

    orders = Orders(remote.redis)
    stream = orders.commands(HIVE)
    remote.redis.xadd(stream, {"order": "not json"})
    for index in range(33):
        orders.command(HIVE, CommandOrder(f"reap:{index}", "reap", name=str(index)))
    hive = Mock()
    hive.herdr.reap_name.return_value = True
    consumer = Consumer(remote.redis, HIVE, hive)
    assert consumer.poll_commands() == 32
    assert hive.herdr.reap_name.call_count == 31
    assert len(remote.redis.xrange(stream)) == 2
    assert consumer.poll_commands() == 2
    assert hive.herdr.reap_name.call_count == 33
    remote.redis.xadd(stream, {"order": json.dumps(asdict(CommandOrder("reap:0", "reap", name="0")))})
    assert consumer.poll_commands() == 1
    assert hive.herdr.reap_name.call_count == 33
    assert remote.redis.xrange(stream) == []


def test_remote_bindings_drop_the_rebound_process_and_cover_every_worker(remote):
    _publish(remote)
    report = json.loads(remote.redis.get(remote.reports.key(HIVE)))
    report["executions"][remote.agent.execution_id]["binding"] = {**BINDING, "rebound": 77}
    remote.redis.set(remote.reports.key(HIVE), json.dumps(report))
    stale = replace(remote.agent, name="engineer@stale-0001", generation=remote.agent.generation + 1)
    assert remote.runtime.bindings([stale, remote.agent]) == {remote.agent.name: BINDING}


def test_a_runtime_without_hive_reports_reaps_local_strays_by_name(remote):
    remote.runtime.hive = None
    remote.runtime.reap = lambda pids: SimpleNamespace(refusal="")
    assert remote.runtime.reap_name("engineer@nobody-0001") is True


def test_the_hive_controller_reads_hive_reports_from_its_store(remote):
    from scripts.swarm import lease
    from scripts.swarm_v2.runtime.routed import hive_controller, routed

    held = lease.acquire(remote.store, "fixture", "controller")
    remote.runtime.hive = None
    hive_controller(routed(environ={}, herdr=remote.runtime), remote.store, "fixture", held)
    assert remote.runtime.hive.redis is remote.redis


@pytest.mark.parametrize("handoff", [False, True])
def test_finished_removed_hive_workers_settle_after_an_absence_lease(remote, handoff):
    from scripts.hive import registry
    from scripts.hive.orders import Orders
    from scripts.inbox.store import InboxStore
    from scripts.swarm import retire_watch
    from scripts.tick.steps import agents as agent_steps

    remote.agent = replace(remote.agent, state="finished")
    remote.store.put_agent("fixture", remote.agent)
    remote.redis.srem(registry.INDEX, HIVE)
    if handoff:
        remote.store.put_handoff("fixture", "task", "continue the task")
    rows = {"task": {"state": "claimed" if handoff else "done", "claimed_by": remote.agent.name}}
    ledger = Mock()
    ledger.update_task.return_value = {"state": "open", "claimed_by": ""}

    for now in (NOW, NOW + registry.LIVE_MS - 1):
        assert agent_steps._reap("fixture", remote.store, ledger, remote.runtime, rows, now) == [
            f"could not retire {remote.agent.name}, retrying next tick"
        ]
        assert len(remote.store.agents("fixture")) == 1
    assert len(remote.redis.xrange(Orders(remote.redis).commands(HIVE))) == 1

    actions = agent_steps._reap("fixture", remote.store, ledger, remote.runtime, rows, NOW + registry.LIVE_MS)

    assert actions == [f"retired {remote.agent.name}"]
    assert remote.store.agents("fixture") == []
    assert retire_watch.rows(remote.store, "fixture") == []
    assert remote.store.claimant("fixture", "task") is None
    assert remote.store.execution_registry.occupants("fixture")[remote.agent.seat].state == "finished"
    exit_record = InboxStore(remote.redis).seats.exit_of(remote.agent.name)
    assert exit_record["reason"] == "exited"
    assert exit_record["seat"] == (remote.agent.seat if handoff else "")
    assert len(remote.redis.xrange(Orders(remote.redis).commands(HIVE))) == 1


@pytest.mark.parametrize("protection", ["indexed", "heartbeat", "report", "working", "local", "unreadable"])
def test_removed_hive_retirement_requires_expired_host_evidence(
    remote: SimpleNamespace, protection: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dataclasses import asdict

    from scripts.hive import registry
    from scripts.swarm import fencing
    from scripts.tick.steps import agents as agent_steps

    monkeypatch.setattr("scripts.swarm.runtime.time.time", lambda: NOW / 1000)
    remote.agent = replace(remote.agent, state="finished")
    remote.store.put_agent("fixture", remote.agent)
    remote.redis.srem(registry.INDEX, HIVE)
    rows = {"task": {"state": "done"}}
    ledger = Mock()
    agent_steps._reap("fixture", remote.store, ledger, remote.runtime, rows, NOW)
    if protection == "indexed":
        remote.redis.sadd(registry.INDEX, HIVE)
    elif protection == "heartbeat":
        remote.redis.hset(registry.key(HIVE), "heartbeat_at", NOW + registry.LIVE_MS)
    elif protection == "report":
        _publish(remote)
    elif protection == "working":
        working = replace(remote.agent, state="working")
        fencing.write(
            remote.store, "fixture", lambda doc: doc["executions"].update({working.execution_id: asdict(working)})
        )
        remote.store.project_agent("fixture", working, remote.agent)
        remote.agent = working
        rows["task"] = {"state": "claimed", "claimed_by": remote.agent.name}
    elif protection == "local":
        monkeypatch.setenv("SWARM_HIVE_ID", HIVE)
    else:
        remote.redis.hset(registry.key(HIVE), "heartbeat_at", "unknown")

    agent_steps._reap("fixture", remote.store, ledger, remote.runtime, rows, NOW + registry.LIVE_MS)

    assert len(remote.store.agents("fixture")) == 1
    ledger.update_task.assert_not_called()


def test_a_hive_agent_finished_during_its_reap_stays_finished(remote, monkeypatch):
    from scripts.tick.steps import agents as agent_steps

    _publish(remote)
    observe = remote.runtime.observe

    def finish_then_observe(agent):
        monkeypatch.setattr(remote.runtime, "observe", observe)
        remote.store.put_agent("fixture", replace(agent, state="finished"))
        return observe(agent)

    monkeypatch.setattr(remote.runtime, "observe", finish_then_observe)
    rows = {"task": {"state": "claimed", "claimed_by": remote.agent.name}}
    agent_steps._reap("fixture", remote.store, Mock(), remote.runtime, rows, NOW)
    assert [a.state for a in remote.store.agents("fixture")] == ["finished"]


@pytest.mark.parametrize("signal", ["index", "heartbeat", "report"])
def test_a_returning_hive_resets_the_absence_lease(
    remote: SimpleNamespace, signal: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.hive import registry
    from scripts.tick.steps import agents as agent_steps

    monkeypatch.setattr("scripts.swarm.runtime.time.time", lambda: NOW / 1000)
    remote.agent = replace(remote.agent, state="finished")
    remote.store.put_agent("fixture", remote.agent)
    remote.redis.srem(registry.INDEX, HIVE)
    rows = {"task": {"state": "done"}}
    ledger = Mock()
    agent_steps._reap("fixture", remote.store, ledger, remote.runtime, rows, NOW)
    if signal == "index":
        remote.redis.sadd(registry.INDEX, HIVE)
    elif signal == "heartbeat":
        remote.redis.hset(registry.key(HIVE), "heartbeat_at", NOW + registry.LIVE_MS)
    else:
        _publish(remote)
    agent_steps._reap("fixture", remote.store, ledger, remote.runtime, rows, NOW + registry.LIVE_MS)
    remote.redis.srem(registry.INDEX, HIVE)
    remote.redis.delete(registry.key(HIVE), remote.reports.key(HIVE))
    agent_steps._reap("fixture", remote.store, ledger, remote.runtime, rows, NOW + registry.LIVE_MS * 2)
    assert len(remote.store.agents("fixture")) == 1

    agent_steps._reap("fixture", remote.store, ledger, remote.runtime, rows, NOW + registry.LIVE_MS * 3)

    assert remote.store.agents("fixture") == []


@pytest.mark.parametrize("identity", ["execution", "generation"])
def test_a_later_execution_cannot_inherit_a_removed_hive_absence_lease(remote, identity):
    from scripts.hive import registry

    first = replace(remote.agent, state="finished")
    remote.redis.srem(registry.INDEX, HIVE)
    assert not remote.runtime.hive.removed(first, NOW)
    assert remote.runtime.hive.removed(first, NOW + registry.LIVE_MS)
    remote.redis.sadd(registry.INDEX, HIVE)
    remote.redis.srem(registry.INDEX, HIVE)
    successor = (
        replace(first, execution_id="later")
        if identity == "execution"
        else replace(first, generation=first.generation + 1)
    )

    assert not remote.runtime.hive.removed(successor, NOW + registry.LIVE_MS * 2)
    assert not remote.runtime.hive.removed(successor, NOW + registry.LIVE_MS * 3 - 1)
    assert remote.runtime.hive.removed(successor, NOW + registry.LIVE_MS * 3)


@pytest.mark.parametrize("state", ["working", "starting", "retiring", "awaiting-decision"])
def test_absent_hive_evidence_cannot_settle_a_nonfinished_execution(remote, state):
    from scripts.hive import registry

    remote.redis.srem(registry.INDEX, HIVE)
    agent = replace(remote.agent, state=state)

    assert not remote.runtime.hive.removed(agent, NOW)
    assert not remote.runtime.hive.removed(agent, NOW + registry.LIVE_MS)


def test_forgetting_a_hive_clears_its_pending_absence_observation(remote):
    from scripts.hive import registry
    from scripts.hive.remove import forget

    remote.redis.srem(registry.INDEX, HIVE)
    agent = replace(remote.agent, state="finished")
    assert not remote.runtime.hive.removed(agent, NOW)

    assert forget(remote.redis, HIVE) == ["deleted 1 registry records of remote"]

    assert not remote.runtime.hive.removed(agent, NOW + registry.LIVE_MS)
    assert remote.runtime.hive.removed(agent, NOW + registry.LIVE_MS * 2)


LAUNCHED = 5_000


@pytest.mark.parametrize(
    ("listed", "observed_after", "pod_started_after", "retired"),
    [
        (False, 0, None, True),
        (False, -1, None, False),
        (True, 0, None, False),
        (True, 0, 1, True),
        (True, 0, 0, False),
        (True, 0, -1, False),
        (False, -1, 1, True),
        (None, 0, None, True),
        (None, 0, 1, True),
    ],
)
@pytest.mark.parametrize("remote", [{"launched_at": LAUNCHED}], indirect=True)
@pytest.mark.feature("hive-report-launch-boundaries")
def test_a_paneless_hive_worker_whose_process_or_pod_is_gone_is_retired_and_its_seat_freed(
    remote: SimpleNamespace,
    listed: bool | None,
    observed_after: int,
    pod_started_after: int | None,
    retired: bool,
) -> None:
    from scripts.inbox.store import InboxStore
    from scripts.tick.steps import agents as agent_steps

    agent = replace(remote.agent, pane_id="")
    remote.store.put_agent("fixture", agent)
    _publish(remote, state="unknown")
    report = json.loads(remote.redis.get(remote.reports.key(HIVE)))
    report.update(
        names={True: [agent.name], False: ["someone-else"], None: []}[listed],
        pane_ids=[],
        process_namespace="theirs",
        observed_at=LAUNCHED + remote.reports.STARTUP_MS + observed_after,
    )
    if pod_started_after is not None:
        report["started_at"] = LAUNCHED + pod_started_after
    remote.redis.set(remote.reports.key(HIVE), json.dumps(report))
    remote.store.claim("fixture", "task", agent.name, 60000)
    rows = {"task": {"state": "open", "claimed_by": agent.name}}
    remote.runtime.retire = Mock(side_effect=AssertionError("a gone hive process needs no remote command"))

    actions = agent_steps._reap("fixture", remote.store, Mock(), remote.runtime, rows, LAUNCHED + 10**9)

    if retired:
        assert actions == [f"retired {agent.name}: its hive pane is gone"]
        assert remote.store.agents("fixture") == []
        assert remote.store.claimant("fixture", "task") is None
        assert remote.store.execution_registry.occupants("fixture")[agent.seat].state == "ended"
        exit_record = InboxStore(remote.redis).seats.exit_of(agent.name)
        assert (exit_record["reason"], exit_record["seat"]) == ("stopped", "")
    else:
        assert [found.name for found in remote.store.agents("fixture")] == [agent.name]
        assert remote.store.claimant("fixture", "task") == agent.name


def test_hive_report_carries_the_pod_start_time(remote, monkeypatch):
    from scripts.hive import daemon
    from scripts.swarm.pane import PaneObservation
    from scripts.swarm_v2.runtime import process

    monkeypatch.setattr(process, "local_namespace", lambda: "pod-namespace")
    monkeypatch.setattr(process, "started_ms", lambda: 4321)
    herdr = Mock()
    herdr.live_names.return_value = set()
    herdr.bindings.return_value = {}
    herdr.conversations.return_value = {}
    herdr.observe.return_value = PaneObservation("unknown")
    herdr.reported.return_value = False
    herdr.herdr.return_value = {"panes": []}

    assert daemon.execution_report(remote.redis, HIVE, herdr)["started_at"] == 4321


def test_the_pod_start_time_is_process_one_start_after_boot(tmp_path, monkeypatch):
    from scripts.swarm_v2.runtime import process

    (tmp_path / "stat").write_text("cpu  1 2 3\nbtime 1700000000\nprocesses 9\n")
    (tmp_path / "1").mkdir()
    fields = ["S", *["0"] * 18, "250"]
    (tmp_path / "1" / "stat").write_text(
        f"1 (init) 9 9 9 9 9 9 9 9 9 9 9 9 9 9 9 9 9 9 9 9 9 9 proc) {' '.join(fields)} 0 0\n"
    )
    monkeypatch.setattr(process.os, "sysconf", lambda name: 3 if name == "SC_CLK_TCK" else 0)

    started = process.started_ms(tmp_path)
    assert started == 1700000000 * 1000 + 83333
    assert type(started) is int
    assert process.started_ms(tmp_path / "missing") == 0


def _member_reap(remote: SimpleNamespace, names: list[str]) -> SimpleNamespace:
    """Reap a paneless hive member twice against a hive listing ``names``; return agent, ledger and actions."""
    from scripts.swarm.pane import PaneObservation
    from scripts.tick.steps import agents as agent_steps

    agent = replace(remote.agent, pane_id="")
    remote.store.put_agent("fixture", agent)
    _publish(remote, state="unknown")
    report = json.loads(remote.redis.get(remote.reports.key(HIVE)))
    report["names"] = names or [agent.name]
    remote.redis.set(remote.reports.key(HIVE), json.dumps(report), ex=45)
    remote.store.claim("fixture", "task", agent.name, 60000)
    rows = {"task": {"state": "claimed", "claimed_by": agent.name, "branch": "kept"}}
    ledger = Mock()
    ledger.update_task.return_value = {"state": "open", "claimed_by": ""}
    remote.runtime.observe = Mock(return_value=PaneObservation("unknown"))
    remote.runtime.retire = Mock(side_effect=AssertionError("a vanished hive member needs no remote command"))
    now = LAUNCHED + remote.reports.STARTUP_MS
    actions = agent_steps._reap("fixture", remote.store, ledger, remote.runtime, rows, now)
    again = agent_steps._reap("fixture", remote.store, ledger, remote.runtime, rows, now + 1)
    return SimpleNamespace(agent=agent, ledger=ledger, rows=rows, actions=actions, again=again)


@pytest.mark.parametrize("remote", [{"launched_at": LAUNCHED, "target": {}}], indirect=True)
def test_a_claim_whose_agent_left_its_hive_member_list_is_reopened_once(remote: SimpleNamespace) -> None:
    from scripts.inbox.store import InboxStore

    reaped = _member_reap(remote, ["someone-else"])
    agent = reaped.agent

    assert reaped.actions == [f"retired {agent.name}: its hive no longer lists it, task task reopened"]
    assert reaped.again == []
    reaped.ledger.update_task.assert_called_once()
    assert reaped.ledger.update_task.call_args.args[2] == {"state": "open", "claimed_by": ""}
    assert reaped.rows["task"]["branch"] == "kept"
    assert remote.store.agents("fixture") == []
    assert remote.store.claimant("fixture", "task") is None
    assert remote.store.execution_registry.occupants("fixture")[agent.seat].state == "ended"
    exit_record = InboxStore(remote.redis).seats.exit_of(agent.name)
    assert (exit_record["reason"], exit_record["seat"]) == ("stopped", agent.seat)


@pytest.mark.parametrize(
    "remote",
    [{"launched_at": LAUNCHED, "target": {}, "harness": "codex"}, {"launched_at": LAUNCHED, "harness": "codex"}],
    indirect=True,
)
@pytest.mark.feature("hive-empty-census-vanished")
def test_a_fresh_empty_hive_census_releases_its_last_worker_and_claim(remote: SimpleNamespace) -> None:
    from scripts.tick.steps import agents as agent_steps

    agent = replace(remote.agent, pane_id="")
    remote.store.put_agent("fixture", agent)
    _publish(remote, state="unknown")
    now = LAUNCHED + remote.reports.STARTUP_MS
    report = {"names": [], "executions": {}, "observed_at": now, "started_at": LAUNCHED - 1}
    remote.redis.set(remote.reports.key(HIVE), json.dumps(report), ex=45)
    remote.store.claim("fixture", "task", agent.name, 60000)
    rows = {"task": {"state": "claimed", "claimed_by": agent.name}}
    ledger = Mock()
    ledger.update_task.return_value = {"state": "open", "claimed_by": ""}
    remote.runtime.retire = Mock(side_effect=AssertionError("an absent worker needs no process command"))

    if agent.runtime_target:
        assert remote.runtime.hive.gone(agent)
    assert remote.runtime.hive.vanished(agent, now)
    assert agent_steps._reap("fixture", remote.store, ledger, remote.runtime, rows, now)
    assert remote.store.agents("fixture") == []
    assert remote.store.claimant("fixture", "task") is None
    assert remote.store.execution_registry.occupants("fixture")[agent.seat].state == "ended"
    ledger.update_task.assert_called_once()
    assert ledger.update_task.call_args.args[2] == {"state": "open", "claimed_by": ""}
    assert agent_steps._reap("fixture", remote.store, ledger, remote.runtime, rows, now + 1) == []


@pytest.mark.parametrize("method", ["gone", "vanished"])
@pytest.mark.parametrize("remote", [{"launched_at": LAUNCHED}], indirect=True)
@pytest.mark.parametrize("started_after", [-1, 0])
@pytest.mark.parametrize(
    ("names", "observed_after", "absent"),
    [([], 0, True), ([], 1, True), ([], -1, False), ([], -(10**9), False), (None, 0, False)],
)
@pytest.mark.feature("hive-empty-census-gone")
def test_only_a_fresh_observed_empty_census_proves_absence(
    remote: SimpleNamespace, method: str, started_after: int, names: object, observed_after: int, absent: bool
) -> None:
    observed = LAUNCHED + remote.reports.STARTUP_MS + observed_after
    report = {"names": names, "observed_at": observed, "started_at": LAUNCHED + started_after}
    remote.redis.set(remote.reports.key(HIVE), json.dumps(report), ex=45)
    now = LAUNCHED + remote.reports.STARTUP_MS

    found = (
        remote.runtime.hive.gone(remote.agent) if method == "gone" else remote.runtime.hive.vanished(remote.agent, now)
    )

    assert found is absent


@pytest.mark.parametrize("remote", [{"launched_at": LAUNCHED, "target": {}}], indirect=True)
def test_a_claim_whose_agent_its_hive_still_lists_is_kept(remote: SimpleNamespace) -> None:
    reaped = _member_reap(remote, [])
    agent = reaped.agent

    assert reaped.actions == [f"suspect {agent.name}: its runtime did not answer"]
    reaped.ledger.update_task.assert_not_called()
    assert [found.name for found in remote.store.agents("fixture")] == [agent.name]
    assert remote.store.claimant("fixture", "task") == agent.name


@pytest.mark.feature("removed-hive-member-reaped")
@pytest.mark.parametrize(
    ("protection", "retired"),
    [
        ("", True),
        ("stale", True),
        ("indexed", False),
        ("heartbeat", False),
        ("unreadable", False),
        ("starting", False),
    ],
)
@pytest.mark.parametrize("state", ["retiring", "suspect"])
@pytest.mark.parametrize("remote", [{"launched_at": LAUNCHED, "target": {}}], indirect=True)
def test_a_member_of_a_removed_hive_is_dropped_and_its_task_reopened(
    remote: SimpleNamespace, state: str, protection: str, retired: bool
) -> None:
    from scripts.hive import registry
    from scripts.swarm.pane import PaneObservation
    from scripts.tick.steps import agents as agent_steps

    agent = replace(remote.agent, pane_id="", state=state)
    remote.store.put_agent("fixture", agent)
    remote.redis.srem(registry.INDEX, HIVE)
    now = LAUNCHED + remote.reports.STARTUP_MS
    if protection == "starting":
        now -= 1
    elif protection == "stale":
        remote.redis.hset(registry.key(HIVE), "heartbeat_at", now - registry.LIVE_MS - 1)
    elif protection == "indexed":
        remote.redis.sadd(registry.INDEX, HIVE)
    elif protection == "heartbeat":
        remote.redis.hset(registry.key(HIVE), "heartbeat_at", now)
    elif protection == "unreadable":
        remote.redis.hset(registry.key(HIVE), "heartbeat_at", "unknown")
    remote.store.claim("fixture", "task", agent.name, 60000)
    rows = {"task": {"state": "claimed", "claimed_by": agent.name}}
    ledger = Mock()
    ledger.update_task.return_value = {"state": "open", "claimed_by": ""}
    remote.runtime.observe = Mock(return_value=PaneObservation("unknown"))
    remote.runtime.retire = Mock(side_effect=AssertionError("a removed hive takes no remote command"))

    actions = agent_steps._reap("fixture", remote.store, ledger, remote.runtime, rows, now)

    if retired:
        assert actions == [f"retired {agent.name}: its hive no longer lists it, task task reopened"]
        assert remote.store.agents("fixture") == []
        assert remote.store.claimant("fixture", "task") is None
        assert ledger.update_task.call_args.args[2] == {"state": "open", "claimed_by": ""}
    else:
        assert [found.name for found in remote.store.agents("fixture")] == [agent.name]
        assert remote.store.claimant("fixture", "task") == agent.name
        ledger.update_task.assert_not_called()


@pytest.mark.feature("removed-hive-member-reaped")
@pytest.mark.parametrize("remote", [{"launched_at": LAUNCHED, "target": {}}], indirect=True)
def test_an_agent_that_names_no_hive_never_reads_as_vanished(remote: SimpleNamespace) -> None:
    agent = replace(remote.agent, hive="")

    assert remote.runtime.hive.vanished(agent, LAUNCHED + remote.reports.STARTUP_MS) is False


@pytest.mark.parametrize(
    ("ended", "pod_started_after", "listed", "gone"),
    [
        (False, 1, False, True),
        (True, 1, False, True),
        (False, 0, False, True),
        (True, -1, False, True),
        (False, 1, True, False),
    ],
)
@pytest.mark.parametrize("remote", [{"launched_at": LAUNCHED, "target": {}}], indirect=True)
def test_a_member_of_a_hive_that_restarted_without_it_ends_and_leaves_the_lane_ceiling(
    remote: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    ended: bool,
    pod_started_after: int,
    listed: bool,
    gone: bool,
) -> None:
    from scripts.hive import daemon
    from scripts.swarm import capacity
    from scripts.swarm.pane import PaneObservation
    from scripts.swarm_v2.runtime import process
    from scripts.tick.steps import agents as agent_steps

    agent = replace(remote.agent, pane_id="")
    remote.store.put_agent("fixture", agent)
    monkeypatch.setattr(process, "started_ms", lambda: LAUNCHED + pod_started_after)
    herdr = Mock()
    herdr.live_names.return_value = {agent.name} if listed else set()
    herdr.observe.return_value = PaneObservation("unknown")
    herdr.bindings.return_value = {}
    report = daemon.execution_report(remote.redis, HIVE, herdr)
    assert report["executions"] == {}
    remote.redis.set(remote.reports.key(HIVE), json.dumps(report), ex=45)
    remote.store.claim("fixture", "task", agent.name, 60000)
    rows = {"task": {"state": "done" if ended else "claimed", "claimed_by": agent.name}}
    ledger = Mock()
    ledger.update_task.return_value = {"state": "open", "claimed_by": ""}
    remote.runtime.observe = Mock(return_value=PaneObservation("unknown"))
    remote.runtime.retire = Mock(return_value=False)
    remote.runtime.refusal = Mock(return_value={"process": 0, "refusal": "unsent"})
    assert capacity._busy(remote.store.agents("fixture"))[agent.lane] == 1

    agent_steps._reap("fixture", remote.store, ledger, remote.runtime, rows, LAUNCHED + remote.reports.STARTUP_MS)

    busy = capacity._busy(remote.store.agents("fixture"))[agent.lane]
    assert (remote.store.agents("fixture") == []) is gone
    assert busy == int(not gone)
    assert remote.runtime.retire.called is (ended and not gone)
    assert (remote.store.claimant("fixture", "task") is None) is gone


@pytest.mark.parametrize(
    ("hive", "names", "since", "vanished"),
    [
        (HIVE, ["someone-else"], 0, True),
        (HIVE, ["someone-else"], -1, False),
        (HIVE, [], 0, False),
        (HIVE, "", 0, False),
        ("", ["someone-else"], 0, False),
        ("silent", ["someone-else"], 0, False),
    ],
)
@pytest.mark.parametrize("remote", [{"launched_at": LAUNCHED}], indirect=True)
def test_a_hive_member_vanishes_only_from_a_beating_hive_that_lists_others(
    remote: SimpleNamespace, hive: str, names: object, since: int, vanished: bool
) -> None:
    from scripts.hive import hive_state

    agent = replace(remote.agent, hive=hive, runtime_target={})
    hive_state.indexed(remote.redis, "silent", True)
    _publish(remote, state="unknown")
    report = json.loads(remote.redis.get(remote.reports.key(HIVE)))
    report["names"] = names
    remote.redis.set(remote.reports.key(HIVE), json.dumps(report), ex=45)

    found = remote.runtime.hive.vanished(agent, LAUNCHED + remote.reports.STARTUP_MS + since)

    assert found is vanished


@pytest.mark.parametrize("remote", [{"started_at": LAUNCHED}], indirect=True)
def test_a_hive_member_without_a_launch_time_counts_from_its_start(remote: SimpleNamespace) -> None:
    agent = replace(remote.agent, runtime_target={})
    _publish(remote, state="unknown")
    report = json.loads(remote.redis.get(remote.reports.key(HIVE)))
    report["names"] = ["someone-else"]
    remote.redis.set(remote.reports.key(HIVE), json.dumps(report), ex=45)

    assert not remote.runtime.hive.vanished(agent, LAUNCHED + remote.reports.STARTUP_MS - 1)
    assert remote.runtime.hive.vanished(agent, LAUNCHED + remote.reports.STARTUP_MS)
    assert not remote.runtime.hive.vanished(replace(agent, started_at=0), LAUNCHED + remote.reports.STARTUP_MS)
