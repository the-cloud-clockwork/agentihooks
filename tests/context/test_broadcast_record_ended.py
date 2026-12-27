"""The record of what a session was told leaves the file every tool call reads when the session ends, and comes back when
the session resumes."""

import json
import os
import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from hooks import hook_manager
from hooks.context import broadcast

SID, OTHER = "ended-session", "running-session"
HERE, GONE_PID, NEW_PID = "here", 2**22 + 7, 2**22 + 9
DAY = 86400
TEXT = "[Active Signals]\none signal"


@pytest.fixture(autouse=True)
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    def answers(pid: int, signal: int) -> None:
        if pid == GONE_PID:
            raise ProcessLookupError(pid)

    monkeypatch.setenv("AGENTIHOOKS_TARGET", "claude")
    monkeypatch.setattr(broadcast, "_broadcast_path", lambda: tmp_path / "broadcast.json")
    monkeypatch.setattr(broadcast, "_sessions_path", lambda: tmp_path / "active-sessions.json")
    monkeypatch.setattr(broadcast, "_delivery_state_path", lambda: tmp_path / "delivery.json")
    monkeypatch.setattr(broadcast, "_get_session_channels", lambda session_id: ["brain"])
    monkeypatch.setattr(broadcast, "_local_namespace", lambda: HERE)
    monkeypatch.setattr(broadcast.os, "kill", answers)
    monkeypatch.setattr("hooks.targets.emitter._forced", False)
    monkeypatch.setattr("hooks.targets.emitter._buffer", [])
    entry = {"message": TEXT, "severity": "warning", "persistent": True, "origin": {"id": "signals"}}
    broadcast.reconcile_channel_broadcasts("brain", [entry])
    return tmp_path


@pytest.fixture
def prompt(capsys: pytest.CaptureFixture[str]) -> Callable[[str], bool]:
    def told(session: str) -> bool:
        broadcast.check_and_inject_broadcasts(session)
        return "one signal" in capsys.readouterr().out

    return told


def _start(session: str, pid: int, folder: Path, supersede: bool = True) -> None:
    broadcast.register_session(session, pid=pid, cwd=str(folder), model="opus", supersede=supersede)


def _end(session: str, pid: int) -> None:
    broadcast.mark_session_closed(session, pid)
    broadcast.heartbeat_sessions()


def _holders(state: Path) -> set[str]:
    return set(json.loads((state / "delivery.json").read_text()))


def _everywhere(state: Path) -> set[str]:
    return {sid for path in state.glob("*deliver*.json") for sid in json.loads(path.read_text())}


def _age(state: Path, session: str, seconds: int) -> None:
    path = state / "delivery.json"
    record = json.loads(path.read_text())
    for slot in record[session].values():
        slot["ts"] = time.time() - seconds
    path.write_text(json.dumps(record))


def _last_seen(session: str, seconds: int) -> None:
    sessions = broadcast._load_sessions()
    sessions[session]["last_seen"] = (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat()
    broadcast._save_sessions(sessions)


@pytest.mark.feature("broadcast-record-forgets-ended-session")
def test_an_ended_session_leaves_the_record_a_tool_call_reads(state: Path, prompt: Callable[[str], bool]) -> None:
    _start(SID, NEW_PID, state)
    _start(OTHER, os.getpid(), state)
    assert prompt(SID) and prompt(OTHER)
    _end(SID, NEW_PID)
    assert _holders(state) == {OTHER}
    assert not prompt(OTHER)


@pytest.mark.feature("broadcast-record-forgets-ended-session")
def test_a_sub_agent_whose_process_is_gone_leaves_the_record(state: Path, prompt: Callable[[str], bool]) -> None:
    _start("helper", GONE_PID, state, supersede=False)
    assert prompt("helper")
    broadcast.heartbeat_sessions()
    assert _holders(state) == set()


@pytest.mark.feature("broadcast-record-forgets-ended-session")
def test_a_session_gone_from_the_registry_is_dropped(state: Path, prompt: Callable[[str], bool]) -> None:
    assert prompt("never-registered")
    _age(state, "never-registered", DAY + 60)
    _start(SID, NEW_PID, state)
    assert prompt(SID)
    _age(state, SID, DAY + 60)
    _end(SID, NEW_PID)
    assert _everywhere(state) == {SID}
    _last_seen(SID, DAY + 60)
    broadcast.heartbeat_sessions()
    assert _everywhere(state) == set()


@pytest.mark.feature("broadcast-record-forgets-ended-session")
def test_a_resumed_session_is_not_told_again(state: Path, prompt: Callable[[str], bool]) -> None:
    _start(SID, os.getpid(), state)
    assert prompt(SID)
    _end(SID, os.getpid())
    _start(SID, NEW_PID, state)
    assert not prompt(SID)
    assert _holders(state) == {SID}
    broadcast.heartbeat_sessions()
    assert not prompt(SID)


@pytest.mark.feature("broadcast-record-forgets-ended-session")
def test_the_late_end_of_the_old_process_keeps_a_resumed_session(state: Path, prompt: Callable[[str], bool]) -> None:
    _start(SID, os.getpid(), state)
    assert prompt(SID)
    _start(SID, NEW_PID, state)
    _end(SID, os.getpid())
    assert _holders(state) == {SID}
    assert not prompt(SID)


@pytest.mark.feature("broadcast-record-forgets-ended-session")
def test_a_session_that_may_still_run_keeps_its_record(state: Path, prompt: Callable[[str], bool]) -> None:
    _start("superseded", NEW_PID, state)
    _start("successor", NEW_PID, state)
    _start("handed-off", os.getpid(), state)
    broadcast.mark_handed_off(os.getpid(), "beta")
    holders = {"superseded", "successor", "handed-off", "unregistered"}
    assert all(prompt(session) for session in holders)
    broadcast.heartbeat_sessions()
    assert _holders(state) == holders
    assert not any(prompt(session) for session in holders)


@pytest.mark.feature("broadcast-record-forgets-ended-session")
def test_a_session_that_runs_past_a_day_keeps_its_record(state: Path, prompt: Callable[[str], bool]) -> None:
    _start(SID, os.getpid(), state)
    assert prompt(SID)
    _age(state, SID, DAY + 60)
    _last_seen(SID, DAY + 60)
    broadcast.heartbeat_sessions()
    assert broadcast.session_status(SID)["status"] == "alive"
    assert _holders(state) == {SID}
    assert not prompt(SID)


HELPER = "helper"


@pytest.fixture
def helper(state: Path, prompt: Callable[[str], bool], monkeypatch: pytest.MonkeyPatch) -> str:
    """A sub agent of a running session, both told the standing text."""
    monkeypatch.setattr("hooks.context.account_sessions.agent_pid", os.getpid)
    monkeypatch.setattr("hooks.config.BRAIN_ENABLED", False)
    _start(SID, os.getpid(), state)
    _start(HELPER, os.getpid(), state, supersede=False)
    assert prompt(SID) and prompt(HELPER)
    return HELPER


def _stop(**agent: str) -> None:
    hook_manager.on_subagent_stop({"session_id": SID, **agent})


def _tool_call(agent: str) -> str:
    return broadcast.get_pretool_context(SID, agent_id=agent) or ""


def _news(text: str) -> None:
    entry = {"message": text, "severity": "warning", "persistent": True, "origin": {"id": "news"}}
    broadcast.reconcile_channel_broadcasts("brain", [entry])


def _aside(state: Path) -> dict[str, dict[str, object]]:
    return json.loads((state / "broadcast_delivery_ended.json").read_text())


@pytest.mark.feature("broadcast-record-forgets-ended-sub-agent")
def test_an_ended_sub_agent_leaves_the_record_while_its_session_runs(
    state: Path, prompt: Callable[[str], bool], helper: str
) -> None:
    _stop(agent_id=helper)
    assert _holders(state) == {SID}
    assert _everywhere(state) == {SID, helper}
    assert not prompt(SID)


@pytest.mark.feature("broadcast-record-forgets-ended-sub-agent")
def test_a_continued_sub_agent_is_told_only_what_is_new(
    state: Path, helper: str, capsys: pytest.CaptureFixture[str]
) -> None:
    _stop(agent_id=helper)
    hook_manager.on_subagent_start({"session_id": SID, "agent_id": helper, "cwd": str(state)})
    assert "one signal" not in capsys.readouterr().out
    assert _holders(state) == {SID, helper}
    assert "one signal" not in _tool_call(helper)
    _news("[News]\nfresh word")
    assert "fresh word" in _tool_call(helper)


@pytest.mark.feature("broadcast-record-forgets-ended-sub-agent")
def test_a_sub_agent_whose_stop_was_held_is_not_told_again(state: Path, helper: str) -> None:
    _stop(agent_id=helper)
    assert "one signal" not in _tool_call(helper)
    broadcast.heartbeat_sessions()
    assert _holders(state) == {SID, helper}
    _stop(agent_id=helper)
    assert _holders(state) == {SID}


@pytest.mark.feature("broadcast-record-forgets-ended-sub-agent")
def test_a_stop_without_an_agent_id_keeps_the_record_of_the_session(state: Path, helper: str) -> None:
    _stop()
    assert _holders(state) == {SID, helper}
    assert broadcast.session_status(SID)["status"] == "alive"


@pytest.mark.feature("broadcast-record-forgets-ended-sub-agent")
def test_a_compaction_drops_a_record_that_lies_aside(state: Path, prompt: Callable[[str], bool], helper: str) -> None:
    _end(helper, os.getpid())
    hook_manager.on_pre_compact({"session_id": SID, "agent_id": helper})
    assert _everywhere(state) == {SID}
    _start(helper, os.getpid(), state, supersede=False)
    assert prompt(helper)


@pytest.mark.feature("broadcast-record-forgets-ended-sub-agent")
def test_a_record_in_both_files_is_joined(state: Path, helper: str) -> None:
    _end(helper, os.getpid())
    before = _aside(state)[helper]
    late = {"brain/late": {"hash": "late", "ts": time.time()}}
    live = json.loads((state / "delivery.json").read_text())
    (state / "delivery.json").write_text(json.dumps({**live, helper: late}))
    broadcast.heartbeat_sessions()
    assert _aside(state)[helper] == {**before, **late}
