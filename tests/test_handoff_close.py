from __future__ import annotations

from pathlib import Path

import pytest

from hooks.lifecycle import handoff_close
from scripts.terminate_agent import Process, Session, validate


@pytest.mark.parametrize(
    ("payload", "environ", "status", "expected"),
    [
        ({}, {}, "handed_off", True),
        ({}, {}, "alive", False),
        ({}, {handoff_close.CLOSE_ENV: "0"}, "handed_off", False),
        ({"agent_id": "a1"}, {}, "handed_off", False),
        ({"stop_hook_active": True}, {}, "handed_off", False),
    ],
)
def test_only_a_handed_off_session_closes_at_its_stop(payload, environ, status, expected):
    assert handoff_close.due(payload, environ, status) is expected


@pytest.mark.parametrize(("returncode", "present", "kept"), [(0, True, False), (0, False, False), (1, True, True)])
def test_closing_terminates_this_session_after_marking_its_terminal_to_exit(
    monkeypatch, tmp_path, returncode, present, kept
):
    monkeypatch.setattr(handoff_close.shutil, "which", lambda name: "/bin/agentihooks")
    assert handoff_close.close_command(4242) == [
        "/bin/agentihooks",
        "terminate-agent",
        "4242",
        "--type",
        "any",
        "--force-shared",
    ]
    ran = []

    def run(argv, **kwargs):
        ran.append((argv, kwargs))
        return handoff_close.subprocess.CompletedProcess(argv, returncode)

    monkeypatch.setattr(handoff_close.subprocess, "run", run)
    marker, record, claim = tmp_path / "closing-42", tmp_path / "handed-off-42-sid-1", tmp_path / "claim"
    claim.touch()
    if present:
        record.touch()
    handoff_close.close(["/bin/agentihooks", "terminate-agent", "42"], marker, record, claim)
    options = {"stdin": handoff_close.subprocess.DEVNULL, "capture_output": True, "timeout": 120, "check": False}
    assert marker.exists() and ran == [(["/bin/agentihooks", "terminate-agent", "42"], options)]
    assert record.exists() is kept
    assert claim.exists() is not kept


def _stop(monkeypatch, tmp_path, status, pid=4242):
    scheduled = []
    monkeypatch.setattr("hooks.lifecycle.handoff_close._home", lambda: tmp_path)
    monkeypatch.setattr("hooks.context.broadcast._load_sessions", lambda: {"sid-1": {"status": status}})
    monkeypatch.setattr("hooks.context.account_sessions.agent_pid", lambda: pid)
    monkeypatch.setattr(handoff_close, "_closing_marker", lambda pid, environ: tmp_path / f"closing-{pid}")
    monkeypatch.setattr("hooks._async.fork_and_call", lambda fn, *args, **kwargs: scheduled.append(args))
    monkeypatch.delenv(handoff_close.CLOSE_ENV, raising=False)
    return scheduled


def test_a_handed_off_stop_schedules_the_close_once(monkeypatch, tmp_path):
    scheduled = _stop(monkeypatch, tmp_path, "handed_off")
    assert handoff_close.on_stop({"session_id": "sid-1"}) is True
    assert handoff_close.on_stop({"session_id": "sid-1"}) is False
    assert len(scheduled) == 1
    assert scheduled[0] == (
        [handoff_close.close_command(4242)[0], "terminate-agent", "4242", "--type", "any", "--force-shared"],
        tmp_path / "closing-4242",
        tmp_path / "handed-off-4242-sid-1",
        tmp_path / "handoff-close-4242-sid-1.claim",
    )


def test_a_live_session_stop_schedules_nothing(monkeypatch, tmp_path):
    scheduled = _stop(monkeypatch, tmp_path, "alive")
    assert handoff_close.on_stop({"session_id": "sid-1"}) is False
    assert scheduled == []


def test_an_unregistered_session_stop_schedules_nothing(monkeypatch, tmp_path):
    scheduled = _stop(monkeypatch, tmp_path, "handed_off")
    assert handoff_close.on_stop({"session_id": "sid-unknown"}) is False
    assert scheduled == []


def test_a_codex_process_whose_resumed_successor_took_its_session_still_closes(monkeypatch, tmp_path):
    scheduled = _stop(monkeypatch, tmp_path, "alive")
    handoff_close.handoff_record(4242, "sid-1").touch()
    assert handoff_close.handoff_record(4242, "sid-1") == tmp_path / "handed-off-4242-sid-1"
    assert handoff_close.on_stop({"session_id": "sid-1"}) is True
    assert [command[2:] for command, *_ in scheduled] == [["4242", "--type", "any", "--force-shared"]]
    assert handoff_close.handoff_record(4242, "sid-1").exists()


def test_a_handoff_recorded_for_another_process_or_session_closes_nothing(monkeypatch, tmp_path):
    scheduled = _stop(monkeypatch, tmp_path, "alive")
    handoff_close.handoff_record(4243, "sid-1").touch()
    handoff_close.handoff_record(4242, "sid-2").touch()
    assert handoff_close.on_stop({"session_id": "sid-1"}) is False
    assert scheduled == []


def test_each_process_of_a_resumed_conversation_closes_once(monkeypatch, tmp_path):
    first = _stop(monkeypatch, tmp_path, "handed_off")
    assert handoff_close.on_stop({"session_id": "sid-1"}) is True
    second = _stop(monkeypatch, tmp_path, "handed_off", pid=5151)
    assert handoff_close.on_stop({"session_id": "sid-1"}) is True
    assert handoff_close.on_stop({"session_id": "sid-1"}) is False
    assert [command[2] for command, *_ in first + second] == ["4242", "5151"]


@pytest.mark.feature("handoff-close-ends-a-session-that-launched-sub-agents")
def test_the_handoff_close_forces_past_the_sub_agent_sessions_registered_on_its_pid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert "--force-shared" in handoff_close.close_command(4242)
    assert handoff_close.close_command(4242, keep_pane=True)[-2:] == ["--force-shared", "--keep-pane"]
    agent = Process(200, 190, 190, 190, 100, "S", "claude", ("claude",))
    main_session = Session("uuid-main", "claude", "master", agent, "/repo", "alive")
    sub_agent = Session("uuid-sub", "claude", "master", agent, "/repo", "alive")
    table = {
        100: Process(100, 1, 100, 100, 100, "S", "python", ("python",)),
        190: Process(190, 1, 190, 190, 100, "S", "bash", ("bash",)),
        200: agent,
    }
    monkeypatch.setattr("scripts.terminate_agent.processes", lambda proc=Path("/proc"): table)
    monkeypatch.setattr("scripts.terminate_agent.os.getpid", lambda: 100)
    with pytest.raises(ValueError, match="shared by other session UUIDs: uuid-sub"):
        validate(main_session, [main_session, sub_agent])
    assert validate(main_session, [main_session, sub_agent], force_shared=True) == [table[190], agent]
