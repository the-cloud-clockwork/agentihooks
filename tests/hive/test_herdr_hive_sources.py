from __future__ import annotations

import subprocess
import sys
from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock

import pytest

from scripts.hive import machine, registry
from scripts.hive.auth import HiveError
from scripts.swarm.store import AgentRecord
from scripts.swarm_v2.herdr import hive_agents, hive_session
from scripts.swarm_v2.herdr.catalog import Catalog

pytestmark = pytest.mark.unit
HIVE = "hive-8k2g"
NOW = 1_798_632_000_000
TARGETS = {"0": "ssh://worker@pod-a:2222", "1": "ssh://worker@pod-b:2222"}


def store(monkeypatch: pytest.MonkeyPatch, rows: list[AgentRecord]) -> Any:
    hive = {
        "id": "fixture-hive",
        "name": HIVE,
        "members": {f"worker-{ordinal}": {"heartbeat_at": NOW} for ordinal in TARGETS},
    }
    monkeypatch.setattr(registry, "hives", lambda redis: [hive])
    return SimpleNamespace(redis=object(), slugs=lambda: ["fixture"], agents=lambda slug: rows)


def record(name: str, member: str, **changes: Any) -> AgentRecord:
    return AgentRecord(
        name,
        "eng",
        "fixture-task",
        pane_id="w1:p1",
        harness="codex",
        hive="fixture-hive",
        member=member,
        execution_id=name,
        **changes,
    )


def pane(**changes: Any) -> dict[str, Any]:
    return {"pane_id": "w1:p1", "terminal_id": "same-terminal", "agent": "codex", "agent_status": "working", **changes}


@pytest.mark.feature("herdr-follows-hive-pods")
def test_store_members_route_colliding_terminal_ids_to_their_own_pods(monkeypatch: pytest.MonkeyPatch) -> None:
    records = [record("first", "worker-0"), record("second", "worker-1")]
    source = store(monkeypatch, records)
    read = Mock(return_value=[pane()])
    active, held = hive_agents.collect(source, HIVE, read, TARGETS, NOW)
    assert not held
    assert {agent.target for agent in active} == set(TARGETS.values())
    assert len({agent.key for agent in active}) == 2
    assert len({agent.route for agent in active}) == 2
    assert read.call_count == 2


@pytest.mark.feature("herdr-follows-hive-pods")
def test_an_unavailable_member_does_not_hide_its_healthy_sibling(monkeypatch: pytest.MonkeyPatch) -> None:
    records = [record("first", "worker-0"), record("second", "worker-1")]
    source = store(monkeypatch, records)

    def read(target: str) -> list[dict[str, Any]]:
        if target == TARGETS["0"]:
            raise subprocess.TimeoutExpired("ssh", 10)
        return [pane()]

    active, held = hive_agents.collect(source, HIVE, read, TARGETS, NOW)
    assert [agent.name for agent in active] == ["second"]
    assert held == {hive_agents.identity("fixture", records[0])}


@pytest.mark.feature("herdr-follows-hive-pods")
def test_ended_records_and_reused_panes_do_not_create_stale_agent_viewers(monkeypatch: pytest.MonkeyPatch) -> None:
    records = [record("ended", "worker-0", state="finished"), record("reused", "worker-1", conversation_id="old")]
    source = store(monkeypatch, records)
    active, held = hive_agents.collect(
        source, HIVE, lambda target: [pane(agent_session={"kind": "id", "value": "new"})], TARGETS, NOW
    )
    assert active == []
    assert not held


@pytest.mark.feature("herdr-follows-hive-pods")
@pytest.mark.parametrize("kind", ["codex", "claude"])
@pytest.mark.parametrize("state", ["working", "idle", "blocked"])
def test_source_metadata_comes_from_the_remote_pane(monkeypatch: pytest.MonkeyPatch, kind: str, state: str) -> None:
    source = store(monkeypatch, [record("first", "worker-0")])
    active, _ = hive_agents.collect(source, HIVE, lambda target: [pane(agent=kind, agent_status=state)], TARGETS, NOW)
    assert [(agent.kind, agent.state) for agent in active] == [(kind, state)]


@pytest.mark.feature("herdr-follows-hive-pods")
def test_waiting_records_keep_their_kind_and_waiting_state(monkeypatch: pytest.MonkeyPatch) -> None:
    source = store(monkeypatch, [replace(record("first", "worker-0"), harness="claude", state="waiting")])
    active, _ = hive_agents.collect(
        source, HIVE, lambda target: [pane(agent="claude", agent_status="idle")], TARGETS, NOW
    )
    assert [(agent.kind, agent.state) for agent in active] == [("claude", "waiting")]


@pytest.mark.feature("herdr-follows-hive-pods")
def test_every_entry_writer_refuses_numbered_hive_labels_before_side_effects() -> None:
    run = Mock()
    label = f"{HIVE}-0"
    writers = [
        lambda: machine.add(cast(Any, None), "ui", TARGETS["0"], label, machine.Delivery("fixture"), run),
        lambda: machine.save(cast(Any, None), "ui", TARGETS["0"], label, run),
        lambda: machine._keep([], TARGETS["0"], label, run),
        lambda: machine.relabel({"id": "fixture"}, label, run),
        lambda: Catalog(run).add(label, TARGETS["0"], "default"),
        lambda: Catalog(run).rename("fixture", label),
    ]
    for write in writers:
        with pytest.raises(HiveError, match="hive code"):
            write()
    run.assert_not_called()


@pytest.mark.feature("herdr-follows-hive-pods")
def test_viewer_ssh_is_strict_and_never_takes_over_or_stops_the_remote_agent() -> None:
    command = hive_session.ssh(TARGETS["0"], "/client/key", "/client/known_hosts", tty=True)
    assert "-tt" in command
    assert "StrictHostKeyChecking=yes" in command
    assert "IdentitiesOnly=yes" in command
    assert "UserKnownHostsFile=/client/known_hosts" in command
    assert "ForwardAgent=no" in command
    assert "--takeover" not in command
    assert hive_session.INTERVAL_S + hive_session.TIMEOUT_S < 60


@pytest.mark.feature("herdr-follows-hive-pods")
def test_default_session_requires_an_explicit_dedicated_home(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HIVE_HERDR_HOME", raising=False)
    with pytest.raises(SystemExit) as failed:
        hive_session.main(["--hive", HIVE])
    assert failed.value.code == 2


@pytest.mark.feature("herdr-follows-hive-pods")
def test_a_successful_status_command_with_no_server_still_starts_the_dedicated_server(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = Mock(return_value=subprocess.CompletedProcess([], 0, '{"status":"not_running","running":false}', ""))
    opened = Mock()
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(subprocess, "Popen", opened)
    runtime = hive_session.Runtime("fixture-session", {"HOME": "/private", "PATH": "/bin", "ACCOUNT_TOKEN": "fixture"})
    runtime.ensure()
    assert opened.call_args.args[0] == [
        sys.executable,
        "-m",
        "scripts.owned_exec",
        "--no-stdio",
        "--",
        "herdr",
        "--session",
        "fixture-session",
        "server",
    ]
    assert "ACCOUNT_TOKEN" not in opened.call_args.kwargs["env"]
    assert runtime.server is opened.return_value


@pytest.mark.feature("dead-pane-watch-reads-past-shell-line")
def test_the_pane_list_of_a_hive_is_read_behind_its_shell_line(monkeypatch: pytest.MonkeyPatch) -> None:
    answer = '[agentienv] loaded 3 env file(s)\n{"result":{"panes":[{"pane_id":"w1:p1"}]}}\n'
    monkeypatch.setattr(subprocess, "run", Mock(return_value=subprocess.CompletedProcess([], 0, answer, "")))
    assert hive_session.Runtime("fixture-session", {}).panes(TARGETS["0"]) == [{"pane_id": "w1:p1"}]


@pytest.mark.feature("dead-pane-watch-reads-past-shell-line")
@pytest.mark.parametrize("answer", ["", "[agentienv] loaded 3 env file(s)\n"])
def test_a_pane_list_without_an_answer_is_still_refused(monkeypatch: pytest.MonkeyPatch, answer: str) -> None:
    monkeypatch.setattr(subprocess, "run", Mock(return_value=subprocess.CompletedProcess([], 0, answer, "")))
    with pytest.raises(HiveError, match="herdr pane list"):
        hive_session.Runtime("fixture-session", {}).panes(TARGETS["0"])


@pytest.mark.feature("herdr-follows-hive-pods")
@pytest.mark.parametrize(
    ("failure", "reason"),
    [
        (HiveError("herdr pane list: exit 255"), "herdr pane list: exit 255"),
        (OSError("/client/key"), "OSError"),
    ],
    ids=["herdr", "system"],
)
def test_a_worker_that_can_not_be_read_keeps_its_agents_and_leaves_a_log_line(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], failure: Exception, reason: str
) -> None:
    source = store(monkeypatch, [record("first", "worker-0")])
    active, held = hive_agents.collect(source, HIVE, Mock(side_effect=failure), TARGETS, NOW)
    assert not active
    assert len(held) == 1
    said = capsys.readouterr().err
    assert "worker-0" in said
    assert reason in said
    assert "/client/key" not in said
