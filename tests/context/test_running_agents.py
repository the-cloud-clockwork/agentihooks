import json
import os
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from hooks import hook_manager
from hooks.context import account_sessions, broadcast, profile_chain
from hooks.proc import start_time

STARTED = "2026-12-29T10:00:00Z"
LATER = "2026-12-29T11:00:00Z"


@pytest.fixture
def pid() -> Iterator[int]:
    process = subprocess.Popen(["sleep", "300"])
    yield process.pid
    process.kill()
    process.wait()


def record(pid: int, **fields: Any) -> dict[str, Any]:
    here = broadcast._local_namespace()
    return {
        "pid": pid,
        "pid_start": start_time(pid),
        "status": "alive",
        "started_at": STARTED,
        "process_namespace": here,
        **fields,
    }


def listed(sessions: dict[str, dict[str, Any]]) -> list[str]:
    broadcast._save_sessions(sessions)
    return sorted(broadcast.running_agents())


@pytest.mark.feature("agent-class-count")
def test_a_session_whose_process_runs_is_a_running_agent(pid: int) -> None:
    broadcast._save_sessions({"one": record(pid, name="publisher")})
    assert broadcast.running_agents() == {"one": record(pid, name="publisher")}


@pytest.mark.feature("agent-class-count")
@pytest.mark.parametrize("status", ["closed", "dead", "superseded", "handed_off"])
def test_a_session_that_ended_or_handed_off_its_work_is_not_running(pid: int, status: str) -> None:
    assert listed({"over": record(pid, status=status)}) == []


@pytest.mark.feature("agent-class-count")
def test_a_session_whose_process_is_gone_is_not_running() -> None:
    process = subprocess.Popen(["true"])
    gone = record(process.pid)
    process.wait()
    assert listed({"gone": gone}) == []


@pytest.mark.feature("agent-class-count")
def test_an_agent_that_ended_and_waits_to_be_reaped_is_not_running() -> None:
    process = subprocess.Popen(["true"])
    try:
        ended = record(process.pid)
        os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOWAIT)
        assert listed({"ended": ended}) == []
    finally:
        process.wait()


@pytest.mark.feature("agent-class-count")
def test_a_process_that_took_the_number_of_an_ended_agent_is_not_that_agent(pid: int) -> None:
    started = start_time(pid)
    assert started is not None
    assert listed({"reused": record(pid, pid_start=started - 1)}) == []
    assert listed({"before-this-field": record(pid, pid_start=None)}) == ["before-this-field"]


@pytest.mark.feature("agent-class-count")
def test_a_session_of_another_process_table_is_left_to_its_own_machine(pid: int) -> None:
    assert listed({"pod": record(pid, process_namespace="other-boot/pid:[1]")}) == []


@pytest.mark.feature("agent-class-count")
def test_sub_agents_count_with_their_agent_and_one_process_is_one_agent(pid: int) -> None:
    sessions = {
        "late-sub-agent": record(pid, started_at=LATER),
        "agent": record(pid),
        "sub-agent": record(pid, sub_agent=True, started_at="2026-12-29T09:00:00Z"),
        "own": record(os.getpid()),
    }
    assert listed(sessions) == ["agent", "own"]


@pytest.mark.feature("agent-class-count")
def test_an_empty_or_missing_list_holds_no_running_agent() -> None:
    assert broadcast.running_agents() == {}
    assert listed({}) == []


@pytest.mark.feature("agent-class-count")
@pytest.mark.parametrize("text", ["", "{", "[]"])
def test_a_list_that_cannot_be_read_says_nothing_about_the_agents(text: str) -> None:
    broadcast._save_sessions({})
    broadcast._sessions_path().write_text(text)
    with pytest.raises(ValueError):
        broadcast.running_agents()
    assert broadcast.get_active_sessions() == {}


@pytest.mark.feature("agent-class-count")
def test_a_session_start_records_the_class_of_the_folder_its_process_was_started_in(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    package = tmp_path / "agents" / "publisher" / "package"
    package.mkdir(parents=True)
    (package / "command.yml").write_text(json.dumps({"otel": {"agent_class": "publisher"}}))
    monkeypatch.setattr(profile_chain, "read_state", dict)
    agent = subprocess.Popen(["sleep", "300"], cwd=package)
    try:
        monkeypatch.setattr(account_sessions, "agent_pid", lambda: agent.pid)
        hook_manager._register_broadcast_session({"cwd": str(tmp_path)}, "sess-1")
        found = broadcast.running_agents()["sess-1"]
        assert (found["agent_class"], found["pid_start"]) == ("publisher", start_time(agent.pid))
    finally:
        agent.kill()
        agent.wait()


@pytest.fixture
def unlisted(monkeypatch: pytest.MonkeyPatch, pid: int) -> str:
    """The id of a codex process that had its time to open a session."""
    monkeypatch.setattr(account_sessions, "local_processes", lambda: {"claude": {}, "codex": {pid: "work"}})
    monkeypatch.setattr(broadcast, "SETTLE_S", 0)
    return f"codex-{pid}-{start_time(pid)}"


@pytest.mark.feature("agent-class-count")
def test_an_agent_that_opened_no_session_yet_is_found_by_its_process(pid: int, unlisted: str) -> None:
    broadcast._save_sessions({})
    assert broadcast.running_agents() == {unlisted: {"pid": pid, "harness": "codex"}}


@pytest.mark.feature("agent-class-count")
@pytest.mark.usefixtures("unlisted")
def test_a_process_gets_a_minute_to_open_its_session(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(broadcast, "SETTLE_S", 60)
    assert listed({}) == []


@pytest.mark.feature("agent-class-count")
@pytest.mark.usefixtures("unlisted")
@pytest.mark.parametrize(
    ("fields", "found"),
    [({}, ["session"]), ({"status": "handed_off"}, []), ({"status": "closed"}, []), ({"sub_agent": True}, [])],
)
def test_a_process_with_a_session_is_never_counted_by_itself(
    pid: int, fields: dict[str, Any], found: list[str]
) -> None:
    assert listed({"session": record(pid, **fields)}) == found


@pytest.mark.feature("agent-class-count")
def test_a_session_of_another_process_with_that_number_does_not_hide_an_agent(pid: int, unlisted: str) -> None:
    strangers = {
        "ended": record(pid, status="dead", pid_start=1),
        "pod": record(pid, process_namespace="other-boot/pid:[1]"),
    }
    assert listed(strangers) == [unlisted]
