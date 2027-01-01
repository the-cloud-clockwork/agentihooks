import json
import os
import socket
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.codex_session import attach, supervisor
from scripts.codex_session.binding import CONNECTED, TransportRecord
from scripts.scheduler import pane_hosts, pane_probe
from scripts.scheduler.pane_watch import Watch
from scripts.swarm import naming
from scripts.swarm.health import pane_watch
from scripts.swarm.store import APP_SERVER_TRANSPORT, AgentRecord


def owned(monkeypatch: pytest.MonkeyPatch, terminal: str = "terminal") -> tuple[Mock, dict[str, Any], TransportRecord]:
    agent = AgentRecord(
        naming.build("engineer", "a1b2c3", 1),
        "eng",
        "task",
        pane_id="pane",
        execution_id="execution",
        transport=APP_SERVER_TRANSPORT,
    )
    record = TransportRecord(
        "execution",
        1,
        "seat",
        agent.name,
        "task",
        "unix:///socket",
        host_id=socket.gethostname(),
        server_pid=os.getpid(),
        server_start_identity=supervisor.start_time(os.getpid()) or 0,
        state=CONNECTED,
    )
    store = Mock()
    store.slugs.return_value = ["swarm"]
    store.agents.return_value = [agent]
    bindings = Mock()
    bindings.get.return_value = record
    bindings.viewers.return_value = {"pane": "terminal"}
    bindings.viewer_records.return_value = []
    bindings.viewer_executions.return_value = {}
    monkeypatch.setattr(pane_probe, "BindingStore", lambda store: bindings)
    monkeypatch.setattr(pane_probe.herdr_panes, "load", lambda environ: [])
    state: dict[str, Any] = {
        "panes": [{"pane_id": "pane", "terminal_id": terminal}],
        "process_info": {"shell_pid": 1, "foreground_processes": [{"name": "bash", "pid": 1}]},
    }

    def cli(argv: list[str], environ: dict[str, str]) -> dict[str, Any]:
        return {"panes": state["panes"]} if argv[:2] == ["pane", "list"] else {"process_info": state["process_info"]}

    monkeypatch.setattr(pane_probe, "call", cli)
    return store, state, record


def test_process_probe_matches_terminal_and_actual_server_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    store, state, record = owned(monkeypatch)
    rows = pane_probe.observe({}, store)
    assert len(rows) == 1 and rows[0]["agent_alive"] is True and rows[0]["viewer_alive"] is False
    state["process_info"]["foreground_processes"] = [{"name": "codex", "pid": 1}]
    assert pane_probe.observe({}, store)[0]["viewer_alive"] is True
    state["panes"][0]["terminal_id"] = "operator-terminal"
    assert pane_probe.observe({}, store)[0]["owned"] is False


def test_foreign_server_process_and_missing_pane_are_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    store, state, record = owned(monkeypatch)
    binding = Mock()
    binding.viewer_records.return_value = []
    binding.viewer_executions.return_value = {}
    binding.get.return_value = replace(record, host_id="another-machine")
    monkeypatch.setattr(pane_probe, "BindingStore", lambda store: binding)
    assert pane_probe.observe({}, store)[0]["owned"] is False
    binding.get.return_value = record
    binding.viewers.return_value = {"pane": "terminal"}
    state["panes"] = []
    assert pane_probe.observe({}, store) == []


def test_action_rechecks_identity_without_touching_a_reused_pane(monkeypatch: pytest.MonkeyPatch) -> None:
    store, state, record = owned(monkeypatch)
    expected = pane_probe.observe({}, store)[0]
    state["panes"][0]["terminal_id"] = "operator-terminal"
    monkeypatch.setattr(pane_probe, "connect", lambda: store)
    with pytest.raises(RuntimeError, match="ownership changed"):
        pane_probe.act(expected, "reopen", {})


def test_remote_probe_resolves_its_saved_session_socket(monkeypatch: pytest.MonkeyPatch) -> None:
    done = Mock(returncode=0, stdout="status: running\nsocket: /remote/named/herdr.sock\n")
    called = Mock(return_value=done)
    monkeypatch.setattr(pane_probe.subprocess, "run", called)
    environ = pane_probe.session_environ({"HERDR_SOCKET_PATH": "/local/operator.sock"}, "swarm")
    assert environ["HERDR_SOCKET_PATH"] == "/remote/named/herdr.sock"
    assert called.call_args.args[0][-4:] == ["--session", "swarm", "status", "server"]


@pytest.mark.feature("dead-pane-watch-installed-interpreter")
@pytest.mark.parametrize("action", ["probe", "reopen", "close"])
def test_remote_watch_uses_the_installed_package_command(monkeypatch: pytest.MonkeyPatch, action: str) -> None:
    called = Mock(return_value="[]")
    monkeypatch.setattr(pane_hosts, "run", called)
    backend = pane_hosts.Hosts({})
    backend.catalog = {"machine": {"target": "ssh://worker@automation:2222", "session": "named session"}}
    incoming = None if action == "probe" else '{"pane": "w1:p1"}'
    assert backend._remote("machine", action, incoming) == "[]"
    path_prefix = 'PATH="$PATH:$HOME/.local/bin"'
    assert called.call_args.args[0][-1] == f"{path_prefix} agentihooks-pane-probe {action} --session 'named session'"
    assert called.call_args.args[2] == incoming


SHELL_LINE = "[agentienv] loaded 3 env file(s)\n"


def answering(monkeypatch: pytest.MonkeyPatch, answer: str) -> tuple[pane_hosts.Hosts, list[list[str]]]:
    calls: list[list[str]] = []

    def run(argv: list[str], environ: dict[str, str], incoming: str | None = None) -> str:
        calls.append(argv)
        if argv[:3] == ["herdr", "machine", "list"]:
            return json.dumps([{"id": "machine", "target": "ssh://worker@hive:2222"}])
        return answer if argv[0] == "ssh" else "[]"

    monkeypatch.setattr(pane_hosts, "run", run)
    return pane_hosts.Hosts({}), calls


@pytest.mark.feature("dead-pane-watch-reads-past-shell-line")
@pytest.mark.parametrize("before", ["", SHELL_LINE, SHELL_LINE + "Welcome\n\n"])
@pytest.mark.parametrize("rows", [[], [{"pane": "w1:p1", "last_lines": "one\ntwo"}]])
def test_remote_answer_is_read_behind_earlier_shell_lines(
    monkeypatch: pytest.MonkeyPatch, before: str, rows: list[dict[str, Any]]
) -> None:
    backend, _ = answering(monkeypatch, f"{before}{json.dumps(rows)}\n")
    backend.machines()
    assert backend.observe("machine") == rows


@pytest.mark.feature("dead-pane-watch-reads-past-shell-line")
@pytest.mark.parametrize(
    "answer",
    ["", "\n", SHELL_LINE, SHELL_LINE + '[{"pane": "w1', SHELL_LINE + "{}\n", "3\n", "[]\n" + SHELL_LINE],
)
def test_remote_answer_without_a_whole_list_stays_unreachable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, answer: str
) -> None:
    backend, calls = answering(monkeypatch, answer)
    watch = Watch(tmp_path, backend)
    watch.run_pass(1000)
    assert [(row["machine"], row["outcome"]) for row in watch.last_day(1000)] == [("machine", "unreachable")]
    assert len(calls) == 3


@pytest.mark.feature("dead-pane-watch-installed-interpreter")
def test_pane_probe_runs_from_its_installed_command_without_system_python(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    command = Path(sys.executable).with_name("agentihooks-pane-probe")
    monkeypatch.setenv("PATH", str(tmp_path))
    completed = subprocess.run(
        [str(command), "--help"], cwd=tmp_path, capture_output=True, text=True, timeout=10, check=False
    )
    assert completed.returncode == 0, completed.stderr
    assert "probe" in completed.stdout
    assert "--session" in completed.stdout


def test_session_readiness_uses_persisted_thread_path_and_closes_connection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.codex_session import protocol

    record = TransportRecord("execution", 1, "seat", "agent", "task", "unix:///socket", thread_id="thread")
    connection = Mock()
    session = tmp_path / "rollout.jsonl"
    connection.request.return_value = {"thread": {"path": str(session)}}
    monkeypatch.setattr(protocol, "connect", lambda path, timeout: (connection, {}))
    assert attach.session_ready(record) is False
    session.write_text("{}\n")
    assert attach.session_ready(record) is True
    assert connection.close.call_count == 2


def test_current_pod_targets_require_all_live_members_and_use_distinct_node_ports() -> None:
    now = 1000000
    hive = {"name": "hive-jr63", "members": {"worker-0": {"heartbeat_at": now}, "worker-1": {"heartbeat_at": now}}}
    pods = [
        {
            "metadata": {"name": f"worker-{ordinal}", "namespace": "workers"},
            "spec": {"containers": [{"ports": [{"name": "ssh", "containerPort": 2222}]}]},
            "status": {"phase": "Running", "podIP": f"10.1.1.{ordinal + 2}", "hostIP": "10.0.0.2"},
        }
        for ordinal in range(2)
    ]
    services = [
        {
            "metadata": {"namespace": "workers"},
            "spec": {
                "selector": {"statefulset.kubernetes.io/pod-name": f"worker-{ordinal}"},
                "ports": [{"name": "ssh", "nodePort": 2230 + ordinal}],
            },
        }
        for ordinal in range(2)
    ]
    assert pane_hosts.pod_targets(hive, pods, services, "worker", now) == {
        "hive-jr63-0": "ssh://worker@10.0.0.2:2230",
        "hive-jr63-1": "ssh://worker@10.0.0.2:2231",
    }
    assert pane_hosts.pod_targets(hive, pods[:1], services, "worker", now) == {}


def test_refresh_replaces_the_stale_hive_entry_with_exactly_its_two_pods(monkeypatch: pytest.MonkeyPatch) -> None:
    old = {"id": "stale", "label": "hive-jr63", "target": "ssh://worker@old:2222", "session": "default"}
    catalog = [old]
    backend = pane_hosts.Hosts({})
    backend.catalog = {"stale": old}
    backend.retire_after_refresh = {"stale"}

    def command(argv: list[str], environ: dict[str, str], incoming: str | None = None) -> str:
        if argv[:3] == ["herdr", "machine", "list"]:
            return json.dumps(catalog)
        if argv[:3] == ["herdr", "machine", "add"]:
            label = argv[argv.index("--label") + 1]
            catalog.append({"id": label, "label": label, "target": argv[-1]})
        if argv[:3] == ["herdr", "machine", "remove"]:
            catalog[:] = [entry for entry in catalog if entry["id"] != argv[3]]
        return ""

    monkeypatch.setattr(pane_hosts, "run", command)
    backend.refresh({"hive-jr63-0": "ssh://worker@new:2230", "hive-jr63-1": "ssh://worker@new:2231"})
    assert {entry["label"]: entry["target"] for entry in catalog} == {
        "hive-jr63-0": "ssh://worker@new:2230",
        "hive-jr63-1": "ssh://worker@new:2231",
    }


def test_grouped_health_observations_are_read_by_swarm_and_expire() -> None:
    redis = Mock()
    redis.get.return_value = json.dumps(
        {
            "at": 1000,
            "findings": [
                {
                    "kind": "dead-pane-viewer",
                    "summary": "one viewer",
                    "evidence": ["machine/agent"],
                    "threshold": "one incident",
                    "rows": [{"slug": "swarm", "agent": "agent"}],
                }
            ],
        }
    )
    assert pane_watch.findings(redis, "swarm", 1001000)[0].measure == 1
    assert pane_watch.findings(redis, "other", 1001000) == []
    assert pane_watch.findings(redis, "swarm", 1301000) == []
