"""The broadcast session registry never keeps a record that names process one, the container init."""

from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pytest

from hooks.context import broadcast

AGENT_PID = 2**22 + 7


def _init_answers(pid: int, signal: int) -> None:
    if pid not in (1, AGENT_PID):
        raise ProcessLookupError(pid)


def _seen() -> str:
    return (datetime.now(timezone.utc) - timedelta(seconds=10)).isoformat()


def _record(pid: int, status: str, namespace: str) -> dict[str, object]:
    return {"status": status, "pid": pid, "process_namespace": namespace, "last_seen": _seen()}


@pytest.fixture()
def registry(tmp_path: Path) -> Iterator[Path]:
    sessions_file = tmp_path / "active-sessions.json"
    with (
        patch("hooks.context.broadcast._sessions_path", return_value=sessions_file),
        patch("hooks.context.broadcast._local_namespace", return_value="here"),
        patch("hooks.context.broadcast.os.kill", _init_answers),
    ):
        yield sessions_file


@pytest.mark.feature("session-registry-refuses-process-one")
def test_a_registration_naming_process_one_is_not_stored(registry: Path) -> None:
    broadcast._save_sessions({"earlier": _record(1, "alive", "here")})

    broadcast.register_session("orphan", pid=1, cwd=str(registry.parent), model="gpt")
    broadcast.register_session("agent", pid=AGENT_PID, cwd=str(registry.parent), model="opus")
    sessions = broadcast._load_sessions()

    assert "orphan" not in sessions
    assert sessions["earlier"]["status"] == "alive"
    assert sessions["agent"]["pid"] == AGENT_PID


@pytest.mark.feature("session-registry-refuses-process-one")
def test_the_heartbeat_retires_records_naming_process_one(registry: Path) -> None:
    seen = _seen()
    broadcast._save_sessions(
        {
            "init-local": {**_record(1, "alive", "here"), "last_seen": seen},
            "init-handed-off": _record(1, "handed_off", "here"),
            "init-suspect": _record(1, "suspect", "here"),
            "init-statusless": {"pid": 1, "process_namespace": "here", "last_seen": seen},
            "init-foreign": _record(1, "alive", "there"),
            "init-closed": _record(1, "closed", "here"),
            "agent": _record(AGENT_PID, "alive", "here"),
        }
    )

    summary = broadcast.heartbeat_sessions()
    sessions = broadcast._load_sessions()

    assert {sid: info["status"] for sid, info in sessions.items()} == {
        "init-local": "dead",
        "init-handed-off": "dead",
        "init-suspect": "dead",
        "init-statusless": "dead",
        "init-foreign": "dead",
        "init-closed": "closed",
        "agent": "alive",
    }
    assert summary["flipped_dead"] == 5
    assert summary["alive"] == 1
    assert sessions["init-local"]["last_seen"] == seen


@pytest.mark.feature("session-registry-refuses-process-one")
def test_the_heartbeat_saves_a_retirement_when_nothing_else_changes(registry: Path) -> None:
    broadcast._save_sessions({"init": _record(1, "alive", "here"), "gone": _record(AGENT_PID, "closed", "here")})

    broadcast.heartbeat_sessions()

    assert broadcast._load_sessions()["init"]["status"] == "dead"


@pytest.mark.feature("session-registry-refuses-process-one")
def test_the_cleanup_read_retires_records_naming_process_one(registry: Path) -> None:
    broadcast._save_sessions(
        {
            "init-local": _record(1, "alive", "here"),
            "init-foreign": _record(1, "alive", "there"),
            "agent": _record(AGENT_PID, "alive", "here"),
        }
    )

    active = broadcast.get_active_sessions(cleanup=True)
    everything = broadcast.get_active_sessions(include_all=True)

    assert list(active) == ["agent"]
    assert everything["init-local"]["status"] == "dead"
    assert everything["init-foreign"]["status"] == "dead"
