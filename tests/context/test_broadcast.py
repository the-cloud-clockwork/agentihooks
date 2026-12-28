"""Tests for hooks.context.broadcast."""

import os
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pytest

FROZEN_NOW = datetime(2026, 10, 9, 12, 0, tzinfo=timezone.utc)


class Frozen(datetime):
    @classmethod
    def now(cls, tz=None):
        return FROZEN_NOW


@pytest.fixture()
def broadcast_dir(tmp_path):
    """Provide a temp dir for broadcast and session files."""
    return tmp_path


@pytest.fixture()
def sessions_file(broadcast_dir):
    return broadcast_dir / "active-sessions.json"


class TestSessionRegistry:
    def test_register_session(self, broadcast_dir):
        from hooks.context.broadcast import get_active_sessions, register_session

        sessions_file = broadcast_dir / "active-sessions.json"
        with patch("hooks.context.broadcast._sessions_path", return_value=sessions_file):
            register_session("sess-1", pid=os.getpid(), cwd="/home/user/project", model="opus")
            sessions = get_active_sessions()

        assert "sess-1" in sessions
        assert sessions["sess-1"]["cwd"] == "/home/user/project"

    def test_deregister_session(self, broadcast_dir):
        from hooks.context.broadcast import deregister_session, get_active_sessions, register_session

        sessions_file = broadcast_dir / "active-sessions.json"
        with patch("hooks.context.broadcast._sessions_path", return_value=sessions_file):
            register_session("sess-1", pid=os.getpid(), cwd="/tmp", model="sonnet")
            deregister_session("sess-1")
            sessions = get_active_sessions()

        assert "sess-1" not in sessions

    def test_new_session_supersedes_old_for_same_pid(self, broadcast_dir):
        """Second register from the same pid marks the first as superseded.

        Fixes the 'alive session flood' bug where a single Claude Code process
        cycling through sessions (/resume, /clear) left stale 'alive' entries.
        """
        from hooks.context.broadcast import _load_sessions, register_session

        sessions_file = broadcast_dir / "active-sessions.json"
        with patch("hooks.context.broadcast._sessions_path", return_value=sessions_file):
            register_session("sess-old", pid=12345, cwd="/tmp", model="opus")
            register_session("sess-new", pid=12345, cwd="/tmp", model="opus")
            sessions = _load_sessions()

        assert sessions["sess-old"]["status"] == "superseded"
        assert sessions["sess-old"]["superseded_by"] == "sess-new"
        assert sessions["sess-new"]["status"] == "alive"

    def test_subagent_shares_the_pid_without_superseding_its_parent(self, broadcast_dir):
        from hooks.context.broadcast import _load_sessions, register_session

        sessions_file = broadcast_dir / "active-sessions.json"
        with patch("hooks.context.broadcast._sessions_path", return_value=sessions_file):
            register_session("parent", pid=12345, cwd="/tmp", model="opus", account="alpha")
            register_session("agent-1", pid=12345, cwd="/tmp", model="opus", account="alpha", supersede=False)
            sessions = _load_sessions()

        assert sessions["parent"]["status"] == "alive"
        assert sessions["parent"]["account"] == "alpha"
        assert sessions["agent-1"]["status"] == "alive"

    def test_codex_memory_helper_keeps_the_engineer_record(self, broadcast_dir, tmp_path, monkeypatch):
        from hooks.context.broadcast import _load_sessions, register_session

        monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
        sessions_file = broadcast_dir / "active-sessions.json"
        with patch("hooks.context.broadcast._sessions_path", return_value=sessions_file):
            register_session("engineer", pid=12345, cwd="/work/tree", model="gpt-6.1-sol", account="default")
            register_session(
                "helper", pid=12345, cwd=str(tmp_path / "codex" / "memories"), model="gpt-5.6-terra", account="default"
            )
            sessions = _load_sessions()

        assert sessions["engineer"]["status"] == "alive"
        assert sessions["engineer"]["cwd"] == "/work/tree"
        assert sessions["engineer"]["model"] == "gpt-6.1-sol"
        assert sessions["engineer"]["account"] == "default"

    def test_a_named_session_keeps_its_name_across_registrations(self, broadcast_dir):
        from hooks.context.broadcast import name_session, register_session, session_name

        sessions_file = broadcast_dir / "active-sessions.json"
        with patch("hooks.context.broadcast._sessions_path", return_value=sessions_file):
            register_session("sess-a", pid=4242, cwd="/tmp", model="opus")
            register_session("sess-b", pid=5151, cwd="/tmp", model="opus")
            assert name_session(4242, "sw-master-1") == 1
            register_session("sess-a", pid=4242, cwd="/tmp", model="opus")
            assert (session_name(4242), session_name(5151)) == ("sw-master-1", "")
            assert name_session(7777, "nobody") == 0

    def test_a_given_name_registers_unless_the_session_already_has_one(self, broadcast_dir):
        from hooks.context.broadcast import name_session, register_session, session_name

        sessions_file = broadcast_dir / "active-sessions.json"
        with patch("hooks.context.broadcast._sessions_path", return_value=sessions_file):
            register_session("sess-a", pid=4242, cwd="/tmp", model="opus", name="solo-1")
            assert session_name(4242) == "solo-1"
            name_session(4242, "sw-master-1")
            register_session("sess-a", pid=4242, cwd="/tmp", model="opus", name="solo-1")
            assert session_name(4242) == "sw-master-1"

    def test_a_session_registered_again_without_its_inherited_name_drops_it(self, broadcast_dir):
        from hooks.context.broadcast import _load_sessions, register_session, session_name

        sessions_file = broadcast_dir / "active-sessions.json"
        with patch("hooks.context.broadcast._sessions_path", return_value=sessions_file):
            register_session("sess-a", pid=4242, cwd="/tmp", model="opus", name="engineer@d44a5a-0926")
            register_session("sess-a", pid=4242, cwd="/tmp", model="opus")
            assert session_name(4242) == ""
            assert "name" not in _load_sessions()["sess-a"]
            register_session("sess-a", pid=4242, cwd="/tmp", model="opus", name="engineer@d44a5a-0926")
            register_session("sess-a", pid=4242, cwd="/tmp", model="opus", name="solo-2")
            assert session_name(4242) == "solo-2"

    def test_a_launcher_name_survives_a_resume_without_a_name(self, broadcast_dir):
        from hooks.context.broadcast import name_session, register_session, session_name

        sessions_file = broadcast_dir / "active-sessions.json"
        with patch("hooks.context.broadcast._sessions_path", return_value=sessions_file):
            register_session("sess-a", pid=4242, cwd="/tmp", model="opus", name="engineer@d44a5a-0926")
            name_session(4242, "sw-master-1")
            register_session("sess-a", pid=4242, cwd="/tmp", model="opus")
            register_session("sess-a", pid=4242, cwd="/tmp", model="opus")
            assert session_name(4242) == "sw-master-1"

    def test_a_launcher_name_moves_to_the_session_that_supersedes_it_on_the_same_process(self, broadcast_dir):
        from hooks.context.broadcast import _load_sessions, name_session, register_session, session_name

        sessions_file = broadcast_dir / "active-sessions.json"
        with patch("hooks.context.broadcast._sessions_path", return_value=sessions_file):
            register_session("sess-a", pid=4242, cwd="/tmp", model="opus")
            name_session(4242, "sw-master-1")
            register_session("agent-1", pid=4242, cwd="/tmp", model="opus", supersede=False)
            register_session("sess-b", pid=4242, cwd="/tmp", model="opus")
            sessions = _load_sessions()
            assert session_name(4242) == "sw-master-1"
            assert sessions["sess-b"]["name"] == "sw-master-1"
            assert sessions["sess-a"]["superseded_at"] == sessions["sess-b"]["started_at"]
            assert "name" not in sessions["agent-1"]
            register_session("sess-c", pid=5151, cwd="/tmp", model="opus")
            assert "name" not in _load_sessions()["sess-c"]

    def test_handed_off_session_is_marked_and_reported(self, broadcast_dir):
        from hooks.context.broadcast import mark_handed_off, register_session, session_status

        sessions_file = broadcast_dir / "active-sessions.json"
        with patch("hooks.context.broadcast._sessions_path", return_value=sessions_file):
            register_session("sess-a", pid=os.getpid(), cwd="/tmp", model="opus", account="alpha")
            register_session("sess-b", pid=22222, cwd="/tmp", model="opus", account="alpha")
            marked = mark_handed_off(os.getpid(), "beta")
            status = session_status("sess-a")
            other = session_status("sess-b")

        assert marked == ["sess-a"]
        assert status["status"] == "handed_off"
        assert status["handed_off_to"] == "beta"
        assert other["status"] == "alive"

    def test_heartbeat_flips_dead_handed_off_sessions(self, broadcast_dir):
        from hooks.context.broadcast import _load_sessions, heartbeat_sessions, mark_handed_off, register_session

        sessions_file = broadcast_dir / "active-sessions.json"
        with patch("hooks.context.broadcast._sessions_path", return_value=sessions_file):
            register_session("gone", pid=2**22 + 7, cwd="/tmp", model="opus")
            mark_handed_off(2**22 + 7, "beta")
            heartbeat_sessions()
            sessions = _load_sessions()

        assert sessions["gone"]["status"] == "dead"

    @pytest.mark.feature("broadcast-registration-leaves-other-processes-alone")
    def test_register_does_not_touch_other_pids(self, broadcast_dir: Path) -> None:
        """Registering a new session from pid A must not affect sessions from pid B."""
        from hooks.context.broadcast import _load_sessions, register_session

        sessions_file = broadcast_dir / "active-sessions.json"
        with patch("hooks.context.broadcast._sessions_path", return_value=sessions_file):
            register_session("sess-a", pid=11111, cwd="/tmp", model="opus")
            register_session("sess-b", pid=22222, cwd="/tmp", model="opus")
            sessions = _load_sessions()

        assert sessions["sess-a"]["status"] == "alive"
        assert sessions["sess-b"]["status"] == "alive"

    def test_a_registered_session_records_its_process_namespace(self, broadcast_dir):
        from hooks.context.broadcast import _load_sessions, register_session

        sessions_file = broadcast_dir / "active-sessions.json"
        with (
            patch("hooks.context.broadcast._sessions_path", return_value=sessions_file),
            patch("hooks.context.broadcast._local_namespace", return_value="boot-here/pid:[1]"),
        ):
            register_session("sess-a", pid=11111, cwd="/tmp", model="opus")
            sessions = _load_sessions()

        assert sessions["sess-a"]["process_namespace"] == "boot-here/pid:[1]"

    def test_the_local_namespace_comes_from_the_process_identity_module(self):
        from hooks.context.broadcast import _local_namespace

        with patch("scripts.swarm_v2.runtime.process.local_namespace", return_value="boot/pid:[9]"):
            assert _local_namespace() == "boot/pid:[9]"

    @pytest.mark.parametrize(
        ("info", "namespace", "foreign"),
        [
            ({"process_namespace": "there"}, "here", True),
            ({"process_namespace": "here"}, "here", False),
            ({}, "here", False),
            ({"process_namespace": None}, "here", False),
            ({"process_namespace": "there"}, "", True),
            ({}, "", False),
        ],
    )
    def test_only_a_record_from_another_known_namespace_is_foreign(self, info, namespace, foreign):
        from hooks.context.broadcast import foreign_session

        assert foreign_session(info, namespace) is foreign

    def _sessions_at(self, sessions_file, ages):
        from datetime import timedelta

        from hooks.context.broadcast import _save_sessions

        records = {}
        for sid, (namespace, status, age) in ages.items():
            record = {"status": status, "pid": 2**22 + 7, "process_namespace": namespace}
            if age is not None:
                record["last_seen"] = (FROZEN_NOW - timedelta(seconds=age)).isoformat()
            records[sid] = record
        with patch("hooks.context.broadcast._sessions_path", return_value=sessions_file):
            _save_sessions(records)
        return records

    def test_heartbeat_never_judges_a_foreign_pid_and_suspects_only_silent_foreign_records(self, broadcast_dir):
        from datetime import timedelta

        from hooks.context.broadcast import _load_sessions, _save_sessions, heartbeat_sessions

        live_pid, foreign_pid = 4100, 7
        signals = []

        def kill(pid, signal):
            signals.append((pid, signal))
            if pid != live_pid:
                raise ProcessLookupError(pid)

        sessions_file = broadcast_dir / "active-sessions.json"
        records = self._sessions_at(
            sessions_file,
            {
                "local": ("here", "alive", 10),
                "local-second-dead": ("here", "handed_off", 10),
                "local-suspect": ("here", "suspect", 400),
                "local-handed-off-live": ("here", "handed_off", 10),
                "local-closed": ("here", "closed", 10),
                "remote-boundary": ("there", "alive", 300),
                "remote-silent": ("there", "alive", 301),
                "remote-handed-off": ("there", "handed_off", 301),
                "remote-closed": ("there", "closed", 301),
                "remote-old": ("there", "alive", 90000),
                "remote-unstamped": ("there", "alive", None),
            },
        )
        for sid in ("local-suspect", "local-handed-off-live"):
            records[sid]["pid"] = live_pid
        for sid in ("remote-boundary", "remote-silent", "remote-handed-off", "remote-unstamped"):
            records[sid]["pid"] = foreign_pid
        seen = FROZEN_NOW.isoformat()
        records["legacy"] = {"status": "alive", "pid": live_pid, "last_seen": seen}
        records["local-statusless"] = {"pid": live_pid, "process_namespace": "here", "last_seen": seen}
        records["local-pidless"] = {"status": "alive", "process_namespace": "here", "last_seen": seen}
        records["local-bad-pid"] = {"status": "alive", "pid": "x", "process_namespace": "here", "last_seen": seen}
        silent = "2026-10-09T11:54:59+00:00"
        records["remote-statusless"] = {"pid": foreign_pid, "process_namespace": "there", "last_seen": silent}
        started = (FROZEN_NOW - timedelta(seconds=301)).isoformat()
        records["remote-started"] = {
            "status": "alive",
            "pid": foreign_pid,
            "process_namespace": "there",
            "started_at": started,
        }
        records["remote-garbled"] = {
            "status": "alive",
            "pid": foreign_pid,
            "process_namespace": "there",
            "last_seen": "garbage",
        }
        with (
            patch("hooks.context.broadcast._sessions_path", return_value=sessions_file),
            patch("hooks.context.broadcast._local_namespace", return_value="here"),
            patch("hooks.context.broadcast.datetime", Frozen),
            patch("hooks.context.broadcast.os.kill", kill),
        ):
            _save_sessions(records)
            summary = heartbeat_sessions()
            sessions = _load_sessions()

        assert summary == {"alive": 3, "flipped_dead": 4, "pruned": 1, "suspect": 4, "total": 17}
        assert {sid: info.get("status") for sid, info in sessions.items()} == {
            "local": "dead",
            "local-second-dead": "dead",
            "local-suspect": "alive",
            "local-handed-off-live": "handed_off",
            "local-closed": "closed",
            "legacy": "alive",
            "local-statusless": "alive",
            "local-pidless": "dead",
            "local-bad-pid": "dead",
            "remote-boundary": "alive",
            "remote-silent": "suspect",
            "remote-handed-off": "suspect",
            "remote-closed": "closed",
            "remote-unstamped": "alive",
            "remote-statusless": "suspect",
            "remote-started": "suspect",
            "remote-garbled": "alive",
        }
        assert sessions["local-suspect"]["last_seen"] == "2026-10-09T12:00:00Z"
        assert sessions["remote-silent"]["last_seen"] == records["remote-silent"]["last_seen"]
        assert {signal for _, signal in signals} == {0}
        assert foreign_pid not in {pid for pid, _ in signals}

    def test_heartbeat_leaves_a_quiet_foreign_registry_unwritten(self, broadcast_dir):
        from hooks.context.broadcast import heartbeat_sessions

        sessions_file = broadcast_dir / "active-sessions.json"
        self._sessions_at(sessions_file, {"remote": ("there", "alive", 10), "local": ("here", "closed", 10)})
        written = sessions_file.read_text()
        with (
            patch("hooks.context.broadcast._sessions_path", return_value=sessions_file),
            patch("hooks.context.broadcast._local_namespace", return_value="here"),
            patch("hooks.context.broadcast.datetime", Frozen),
            patch("hooks.context.broadcast._save_sessions") as save,
        ):
            assert heartbeat_sessions()["suspect"] == 0

        save.assert_not_called()
        assert sessions_file.read_text() == written

    def test_cleanup_marks_only_local_missing_pids_dead(self, broadcast_dir):
        from hooks.context.broadcast import get_active_sessions

        sessions_file = broadcast_dir / "active-sessions.json"
        self._sessions_at(sessions_file, {"remote": ("there", "alive", 10), "local": ("here", "alive", 10)})
        with (
            patch("hooks.context.broadcast._sessions_path", return_value=sessions_file),
            patch("hooks.context.broadcast._local_namespace", return_value="here"),
        ):
            active = get_active_sessions(cleanup=True)
            everything = get_active_sessions(include_all=True)

        assert list(active) == ["remote"]
        assert everything["local"]["status"] == "dead"

    def test_stale_session_cleaned(self, broadcast_dir):
        """The recorded pid is above any the kernel gives out, so no process can hold it."""
        from hooks.context.broadcast import _save_sessions, get_active_sessions

        sessions_file = broadcast_dir / "active-sessions.json"
        stale = {
            "sess-dead": {
                "started_at": "2026-04-07T00:00:00Z",
                "pid": 999999999,
                "cwd": "/tmp",
                "model": "opus",
            }
        }
        with patch("hooks.context.broadcast._sessions_path", return_value=sessions_file):
            _save_sessions(stale)
            sessions = get_active_sessions(cleanup=True)

        assert "sess-dead" not in sessions


def test_the_old_terminal_never_closes_the_conversation_its_successor_resumed(sessions_file, monkeypatch):
    from hooks.context import broadcast
    from hooks.context.quota_policy import handed_off_block

    monkeypatch.setattr(broadcast, "_sessions_path", lambda: sessions_file)
    monkeypatch.setattr(broadcast, "_local_namespace", lambda: "host")
    cwd = str(sessions_file.parent)
    broadcast.register_session("thread", pid=100, cwd=cwd, model="gpt", account="alpha")
    assert broadcast.mark_handed_off(100, "beta") == ["thread"]
    broadcast.register_session("thread", pid=200, cwd=cwd, model="gpt", account="beta")
    broadcast.mark_session_closed("thread", 100)
    assert broadcast.session_status("thread")["status"] == "alive"
    assert handed_off_block("thread") is None
    broadcast.mark_session_closed("thread", 200)
    assert broadcast.session_status("thread")["status"] == "closed"
    broadcast.register_session("legacy", pid=300, cwd=cwd, model="gpt")
    broadcast.mark_session_closed("legacy")
    assert broadcast.session_status("legacy")["status"] == "closed"


@pytest.mark.feature("broadcast-delivery-file-keeps-session-registry")
def test_a_stopped_subagent_closes_its_record_and_leaves_its_session_alive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hooks import config, hook_manager
    from hooks.context import broadcast

    monkeypatch.setattr(config, "BROADCAST_ENABLED", False)
    monkeypatch.setattr(broadcast, "_sessions_path", lambda: tmp_path / "sessions.json")
    monkeypatch.setattr("hooks.context.account_sessions.agent_pid", os.getpid)
    broadcast.register_session("parent-lifecycle", os.getpid(), str(tmp_path), "canary")
    payload = {"session_id": "parent-lifecycle", "agent_id": "child-lifecycle", "cwd": str(tmp_path)}

    hook_manager.on_subagent_start(payload)
    assert broadcast.session_status("child-lifecycle")["status"] == "alive"
    hook_manager.on_subagent_stop(payload)

    assert broadcast.session_status("child-lifecycle")["status"] == "closed"
    assert broadcast.session_status("parent-lifecycle")["status"] == "alive"
