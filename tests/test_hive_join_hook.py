from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from hooks.context import voice_output
from tests.swarm.client_class import client_class
from tests.test_hook_manager import quiet_session_start as quiet_session_start


def test_hive_hook_starts_and_ends_the_same_execution(monkeypatch, tmp_path):
    from hooks.context import hive_join
    from scripts.hive import join_checks, join_report
    from scripts.swarm import store
    from tests.store_double import StoreDouble

    client = store.RedisStore(StoreDouble())
    client.create(store.SwarmConfig("sw", "/repo", max_eng=1, max_ci=0))
    name = client.next_name("sw", "eng")
    agent = store.AgentRecord(name, "eng", "task", hive="worker", harness="claude", seat="eng-1@sw")
    agent = client.start_execution("sw", agent)
    client.put_agent("sw", agent)
    for name, value in {
        "AGENTIHOOKS_HIVE_ID": "worker",
        "AGENTIHOOKS_SWARM": "sw",
        "AGENTIHOOKS_AGENT_NAME": name,
        "CLAUDE_CONFIG_DIR": str(tmp_path),
        "HERDR_PANE_ID": "pane",
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(store, "connect", lambda: client)
    checks = dict.fromkeys((*join_report.REQUIRED, *join_report.OPTIONAL), True)
    checks["brain"] = False
    monkeypatch.setattr(join_checks, "startup", lambda *args: checks)
    payload = {"session_id": "session", "transcript_path": str(tmp_path / "session.jsonl")}
    hive_join.run(payload, "start")
    report = join_report.read(client.redis, agent)
    assert report["grade"] == "partial"
    assert report["misses"] == {"brain": {"required": False}}
    assert report["context"]["home"] == str(tmp_path)
    assert report["context"]["pane"] == "pane"
    assert report["context"]["transcript_dir"] == str(tmp_path)
    assert report["started_at"] > 0
    assert report["session_id"] == "session"
    client.redis.hdel(client.key("sw", "agents"), agent.name)
    hive_join.run({**payload, "reason": "logout", "exit_status": 0}, "end")
    report = join_report.read(client.redis, agent)
    assert report["exit_reason"] == "logout"
    assert report["status"] == 0
    assert report["ended_at"] >= report["started_at"]
    assert join_report.read(client.redis, replace(agent, generation=agent.generation + 1)) == {}


@pytest.mark.feature("hive-beat-reads-open-join-reports")
@pytest.mark.parametrize(
    ("session", "reason", "status"), [("session", "logout", 0), ("other", "agent gone from the swarm", "ended")]
)
def test_a_session_end_records_its_reason_on_the_report_the_beat_ended_first(
    monkeypatch: pytest.MonkeyPatch, session: str, reason: str, status: str | int
) -> None:
    from hooks.context import hive_join
    from scripts.hive import join_report
    from scripts.swarm import store
    from tests.store_double import StoreDouble

    client = store.RedisStore(StoreDouble())
    client.create(store.SwarmConfig("sw", "/repo", max_eng=1, max_ci=0))
    record = store.AgentRecord(client.next_name("sw", "eng"), "eng", "task", hive="worker", seat="eng-1@sw")
    agent = client.start_execution("sw", record)
    join_report.start(client.redis, "sw", agent, "session", {}, {}, 1000)
    client.put_agent("sw", replace(agent, state="finished"))
    join_report.heartbeat(client.redis, "worker", 1001)
    assert join_report.read(client.redis, agent)["exit_reason"] == join_report.GONE
    monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", "worker")
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "sw")
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", agent.name)
    monkeypatch.setattr(store, "connect", lambda: client)
    hive_join.run({"session_id": session, "reason": "logout", "exit_status": 0}, "end")
    report = join_report.read(client.redis, agent)
    assert (report["exit_reason"], report["status"]) == (reason, status)


def test_session_outside_a_swarm_does_not_connect(monkeypatch):
    from hooks.context import hive_join
    from scripts.swarm import store

    monkeypatch.delenv("AGENTIHOOKS_HIVE_ID", raising=False)
    monkeypatch.delenv("AGENTIHOOKS_SWARM", raising=False)

    def unexpected():
        raise AssertionError("a session outside a swarm must not probe hive access")

    monkeypatch.setattr(store, "connect", unexpected)
    assert hive_join.run({"session_id": "session"}, "start") is None


@pytest.mark.feature("root-hive-join-report")
def test_root_hive_session_writes_its_join_report_without_a_member_id(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from hooks.context import hive_join
    from scripts.hive import join_checks, join_report
    from scripts.swarm import commands, store
    from tests.store_double import StoreDouble

    monkeypatch.delenv("AGENTIHOOKS_HIVE_ID", raising=False)
    monkeypatch.setenv("SWARM_HIVE_ID", "root")
    client = store.RedisStore(StoreDouble())
    client.create(store.SwarmConfig("sw", "/repo", max_eng=1, max_ci=0))
    name = client.next_name("sw", "eng")
    agent = store.AgentRecord(name, "eng", "task", hive=commands.hive_id(), harness="claude", seat="eng-1@sw")
    agent = client.start_execution("sw", agent)
    client.put_agent("sw", agent)
    for key, value in {
        "AGENTIHOOKS_SWARM": "sw",
        "AGENTIHOOKS_AGENT_NAME": name,
        "CLAUDE_CONFIG_DIR": str(tmp_path),
        "HERDR_PANE_ID": "pane",
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(store, "connect", lambda: client)
    monkeypatch.setattr(
        join_checks, "startup", lambda *args: dict.fromkeys((*join_report.REQUIRED, *join_report.OPTIONAL), True)
    )
    hive_join.run({"session_id": "session", "transcript_path": str(tmp_path / "s.jsonl")}, "start")
    report = join_report.read(client.redis, agent)
    assert report["grade"] == "complete"
    assert report["session_id"] == "session"
    assert client.redis.hexists(join_report.key("root"), agent.execution_id)


def _root_session(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[Any, Any, dict[str, str]]:
    from scripts.swarm import commands, store
    from tests.store_double import StoreDouble

    monkeypatch.delenv("AGENTIHOOKS_HIVE_ID", raising=False)
    monkeypatch.setenv("SWARM_HIVE_ID", "root")
    client = store.RedisStore(StoreDouble())
    client.create(store.SwarmConfig("sw", "/repo", max_eng=1, max_ci=0))
    name = client.next_name("sw", "eng")
    agent = store.AgentRecord(name, "eng", "task", hive=commands.hive_id(), harness="claude", seat="eng-1@sw")
    agent = client.start_execution("sw", agent)
    client.put_agent("sw", agent)
    for key, value in {
        "AGENTIHOOKS_SWARM": "sw",
        "AGENTIHOOKS_AGENT_NAME": name,
        "CLAUDE_CONFIG_DIR": str(tmp_path),
        "HERDR_PANE_ID": "pane",
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(store, "connect", lambda: client)
    return client, agent, {"session_id": "session", "transcript_path": str(tmp_path / "s.jsonl")}


@pytest.mark.feature("hive-join-report-tool-repair")
def test_a_tool_call_writes_the_join_report_a_failed_start_left_missing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from unittest.mock import Mock

    from hooks.context import hive_join
    from scripts.hive import join_checks, join_report
    from scripts.storage.errors import StoreGone as RedisConnectionError
    from scripts.swarm import launch_check

    client, agent, payload = _root_session(monkeypatch, tmp_path)
    checks = dict.fromkeys((*join_report.REQUIRED, *join_report.OPTIONAL), True)
    startup = Mock(side_effect=[RedisConnectionError("Connection closed by server."), checks])
    monkeypatch.setattr(join_checks, "startup", startup)
    with pytest.raises(RedisConnectionError):
        hive_join.run(payload, "start")
    assert join_report.read(client.redis, agent) == {}
    hive_join.run(payload, "tool")
    report = join_report.read(client.redis, agent)
    assert (report.get("session_id"), report.get("grade"), report.get("status")) == ("session", "complete", "running")
    assert client.redis.hexists(join_report.key("root"), agent.execution_id)
    assert launch_check.hive_misses(client, agent) == {}
    assert startup.call_count == 2


@pytest.mark.feature("hive-join-report-tool-repair")
def test_only_a_session_start_replaces_the_join_report_of_another_session(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from unittest.mock import Mock

    from hooks.context import hive_join
    from scripts.hive import join_checks, join_report

    client, agent, payload = _root_session(monkeypatch, tmp_path)
    startup = Mock(return_value=dict.fromkeys((*join_report.REQUIRED, *join_report.OPTIONAL), True))
    monkeypatch.setattr(join_checks, "startup", startup)
    hive_join.run(payload, "start")
    hive_join.run({**payload, "session_id": "other"}, "tool")
    assert join_report.read(client.redis, agent)["session_id"] == "session"
    assert startup.call_count == 1
    hive_join.run({**payload, "session_id": "other"}, "start")
    assert join_report.read(client.redis, agent)["session_id"] == "other"
    assert startup.call_count == 2


def test_hive_reports_are_dispatched_at_start_and_end(
    quiet_session_start: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from hooks import hook_manager
    from hooks.context import hive_join

    called = []
    jobs = []

    def fork(func: Any, *args: Any, **kwargs: Any) -> None:
        if kwargs.get("task_name") == "session-start-reports":
            jobs.append((func, args))

    monkeypatch.setattr("hooks._async.fork_and_call", fork)
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "claude")
    monkeypatch.setattr(hive_join, "run", lambda payload, event, *args: called.append((payload, event)))
    monkeypatch.setattr(hook_manager, "_request_trace_flush", lambda *args: None)
    payload = {"session_id": "session", "cwd": str(tmp_path)}
    hook_manager.EVENT_HANDLERS["SessionStart"](payload)
    assert called == []
    assert len(jobs) == 1
    func, args = jobs.pop()
    func(*args)
    flag = voice_output._FLAG_DIR / "session.voice"
    assert flag.resolve().is_relative_to(Path.home().resolve())
    assert voice_output._QUOTA_FLAG == flag.parent / "quota_exhausted"
    assert voice_output._LAST_SPOKE_FLAG == flag.parent / "last_spoke_ts"
    voice_output.set_voice_enabled("session")
    assert flag.read_text() == "1"
    hook_manager.EVENT_HANDLERS["SessionEnd"](payload)
    assert not flag.exists()
    assert called == [(payload, "start"), (payload, "end")]


def test_hive_report_failure_does_not_abort_the_session_or_log_details(monkeypatch):
    from hooks import hook_manager
    from hooks.context import hive_join

    def refused(*args):
        raise ValueError("private detail")

    logged = []
    monkeypatch.setattr(hive_join, "run", refused)
    monkeypatch.setattr(hook_manager, "log", lambda *args: logged.append(args))
    hook_manager._hive_join({"session_id": "session"}, "start")
    assert logged == [("hive join report failed", {"error": "ValueError"})]


def test_hive_hook_reports_defaults_for_the_named_agent_once(monkeypatch):
    from hooks.context import hive_join
    from scripts.hive import join_checks, join_report
    from scripts.swarm import store
    from tests.store_double import StoreDouble

    client = store.RedisStore(StoreDouble())
    client.create(store.SwarmConfig("sw", "/repo", max_eng=2, max_ci=0))
    seated = []
    for slot, task in enumerate(("other", "task"), start=1):
        record = store.AgentRecord(
            client.next_name("sw", "eng"),
            "eng",
            task,
            hive="worker",
            harness="copilot",
            profile="engineer",
            seat=f"eng-{slot}@sw",
            pane_id=f"{task}-pane",
        )
        seated.append(client.start_execution("sw", record))
        client.put_agent("sw", seated[-1])
    other, agent = seated
    for name, value in {
        "AGENTIHOOKS_HIVE_ID": "worker",
        "AGENTIHOOKS_SWARM": "sw",
        "AGENTIHOOKS_AGENT_NAME": agent.name,
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("HERDR_PANE_ID", raising=False)
    monkeypatch.setenv("XXXX", "/leak")
    monkeypatch.setattr(store, "connect", lambda: client)
    monkeypatch.setattr(hive_join.time, "time", lambda: 1792.5)
    calls = []
    checks = dict.fromkeys((*join_report.REQUIRED, *join_report.OPTIONAL), True)
    monkeypatch.setattr(join_checks, "startup", lambda redis, report: calls.append((redis, report)) or checks)
    hive_join.run({}, "start")
    hive_join.run({}, "start")
    context = {
        "home": "",
        "profile": "engineer",
        "harness": "copilot",
        "pane": "task-pane",
        "transcript_dir": "",
        "headed": False,
    }
    assert len(calls) == 1
    assert calls[0][0] is client.redis
    assert calls[0][1] == {
        "agent": agent.name,
        "slug": "sw",
        "execution_id": agent.execution_id,
        "started_at": 1792500,
        "context": context,
    }
    report = join_report.read(client.redis, agent)
    assert (report["session_id"], report["slug"], report["started_at"]) == ("", "sw", 1792500)
    assert join_report.read(client.redis, other) == {}
    hive_join.run({}, "end")
    report = join_report.read(client.redis, agent)
    assert (report["exit_reason"], report["status"], report["ended_at"]) == ("unknown", "ended", 1792500)
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "engineer@nobody")
    assert hive_join.run({"session_id": "next"}, "start") is None
    assert len(calls) == 1


def test_failed_startup_ledger_checks_recover_in_the_same_agent_session(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import Mock

    from hooks.context import hive_join
    from scripts.hive import join_checks, join_report
    from scripts.swarm import launch_check, ledger_client, store
    from tests.store_double import StoreDouble

    client = store.RedisStore(StoreDouble())
    client.create(store.SwarmConfig("sw", "/repo", max_eng=1, max_ci=0))
    agent = client.start_execution(
        "sw", store.AgentRecord(client.next_name("sw", "eng"), "eng", "task", hive="worker", seat="eng-1@sw")
    )
    client.put_agent("sw", agent)
    for key, value in {
        "AGENTIHOOKS_HIVE_ID": "worker",
        "AGENTIHOOKS_SWARM": "sw",
        "AGENTIHOOKS_AGENT_NAME": agent.name,
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(store, "connect", lambda: client)
    monkeypatch.setattr(hive_join.time, "time", lambda: 1000.0)
    healthy = dict.fromkeys((*join_report.REQUIRED, *join_report.OPTIONAL), True)
    monkeypatch.setattr(join_checks, "cheap", lambda *args: healthy)
    monkeypatch.setattr(join_checks, "github_ready", lambda: True)
    ledger = Mock()
    ledger.join.side_effect = [RuntimeError("temporary refusal"), None]
    ledger._call.side_effect = [RuntimeError("temporary refusal"), {"applied": True}]
    monkeypatch.setattr(ledger_client, "LedgerClient", client_class(ledger))
    payload = {"session_id": "session"}
    hive_join.run(payload, "start")
    before = join_report.read(client.redis, agent)
    assert set(before["misses"]) == {"ledger_join", "ledger_write"}
    monkeypatch.setattr(hive_join.time, "time", lambda: 1030.0)
    hive_join.run(payload, "tool")
    after = join_report.read(client.redis, agent)
    assert after["grade"] == "complete"
    assert after["started_at"] == before["started_at"]
    assert after["session_id"] == "session"
    assert launch_check.misses(client, "sw", agent, {}, {}, False, []) == {}
    hive_join.run(payload, "tool")
    assert ledger.join.call_count == 2
    assert ledger._call.call_count == 2


def test_posttool_dispatch_rechecks_the_agent_hive_report(monkeypatch):
    from hooks import hook_manager

    events = []
    monkeypatch.setattr(hook_manager, "_swarm_outcome", lambda payload: events.append(("outcome", payload)))
    monkeypatch.setattr(hook_manager, "_hive_join", lambda payload, event: events.append((event, payload)))
    monkeypatch.setattr(hook_manager, "_swarm_ledger", lambda payload: events.append(("ledger", payload)))
    payload = {"session_id": "session"}
    hook_manager._swarm_after_tool(payload)
    assert events == [("outcome", payload), ("tool", payload), ("ledger", payload)]


def _events_agent(monkeypatch: pytest.MonkeyPatch, home: Path, harness: str, profile: str) -> tuple[Any, Any]:
    from scripts.hive import join_checks, join_report
    from scripts.swarm import store
    from tests.store_double import StoreDouble

    client = store.RedisStore(StoreDouble())
    client.create(store.SwarmConfig("sw", "/repo", max_eng=1, max_ci=0))
    name = client.next_name("sw", "eng")
    agent = store.AgentRecord(name, "eng", "task", hive="worker", harness=harness, profile=profile, seat="eng-1@sw")
    agent = client.start_execution("sw", agent)
    client.put_agent("sw", agent)
    for key, value in {
        "AGENTIHOOKS_HIVE_ID": "worker",
        "AGENTIHOOKS_SWARM": "sw",
        "AGENTIHOOKS_AGENT_NAME": name,
        "AGENTIHOOKS_PROFILE": "engineer",
        "CLAUDE_CONFIG_DIR": str(home / "claude"),
        "CODEX_HOME": str(home / "codex"),
        "HERDR_PANE_ID": "pane",
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("AGENTIHOOKS_TARGET", raising=False)
    monkeypatch.setattr(store, "connect", lambda: client)
    monkeypatch.setattr(join_checks, "startup", lambda *args: dict.fromkeys(join_report.REQUIRED, True))
    return client, agent


@pytest.mark.feature("hive-join-session-identity")
def test_events_agent_without_harness_or_profile_joins_with_its_session_home(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from hooks.context import hive_join
    from scripts.hive import join_report

    client, agent = _events_agent(monkeypatch, tmp_path, "", "")
    hive_join.run({"session_id": "session"}, "start")
    context = join_report.read(client.redis, agent)["context"]
    assert (context["home"], context["harness"], context["profile"]) == (str(tmp_path / "claude"), "claude", "engineer")


@pytest.mark.feature("hive-join-session-identity")
def test_recorded_harness_and_profile_win_over_the_session_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from hooks.context import hive_join
    from scripts.hive import join_report

    client, agent = _events_agent(monkeypatch, tmp_path, "codex", "planner")
    hive_join.run({"session_id": "session"}, "start")
    context = join_report.read(client.redis, agent)["context"]
    assert (context["home"], context["harness"], context["profile"]) == (str(tmp_path / "codex"), "codex", "planner")


@pytest.mark.feature("hive-join-session-identity")
def test_events_agent_takes_the_session_hook_target_and_no_profile_when_unset(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from hooks.context import hive_join
    from scripts.hive import join_report

    client, agent = _events_agent(monkeypatch, tmp_path, "", "")
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "codex")
    monkeypatch.delenv("AGENTIHOOKS_PROFILE")
    hive_join.run({"session_id": "session"}, "start")
    context = join_report.read(client.redis, agent)["context"]
    assert (context["home"], context["harness"], context["profile"]) == (str(tmp_path / "codex"), "codex", "")
