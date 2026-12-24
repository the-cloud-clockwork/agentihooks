import json
from typing import cast

import pytest

from hooks.context import blocker_window, master_coding
from scripts.swarm import blockers
from scripts.swarm.store import RedisStore, SwarmConfig

pytestmark = pytest.mark.unit

SID = "master-session"
SLUG = "sw"
HOUR = blockers.SUSTAINED_MS


@pytest.fixture
def store(monkeypatch):
    import fakeredis

    redis = fakeredis.FakeRedis(decode_responses=True)
    found = RedisStore(redis)
    found.create(SwarmConfig(SLUG, "/repo", max_eng=1, max_ci=1))
    monkeypatch.setattr("scripts.swarm.store.redis_client", lambda environ=None: redis)
    return found


@pytest.fixture
def master(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path / "ah"))
    master_coding.record_seat(SID, SLUG, "master@sw")
    return tmp_path


def _sustain(store):
    now = blocker_window._now_ms(store)
    blockers.record(store, SLUG, "cat", "boom", now - HOUR)
    blockers.record(store, SLUG, "cat", "boom", now)


def test_a_non_master_session_is_never_touched(store, master):
    assert blocker_window.pretool("Bash", {"command": "echo hi"}, "") == (None, None)
    assert blocker_window.pretool("Bash", {"command": "echo hi"}, "some-other-session") == (None, None)
    assert not master_coding.is_open(SID)


def test_pretool_requires_both_a_session_and_master_status(store, master, monkeypatch):
    monkeypatch.setattr(master_coding, "is_master", lambda session_id: False)
    _sustain(store)
    assert blocker_window.pretool("Read", {}, SID) == (None, None)


@pytest.mark.feature("blockers-launch-an-expert")
def test_a_sustained_blocker_tells_the_master_to_launch_an_expert_and_leaves_the_window_shut(store, master):
    _sustain(store)
    notice, block = blocker_window.pretool("Read", {}, SID)
    assert block is None
    assert notice is not None
    assert f"agentihooks swarm {SLUG} expert start <mission file>" in notice
    assert "allow-master-coding" in notice
    assert not master_coding.is_open(SID)


@pytest.mark.feature("blockers-launch-an-expert")
@pytest.mark.parametrize("sustained", [True, False])
def test_a_window_opened_for_blockers_before_closes_at_the_next_call(store, master, sustained):
    master_coding.path(SID).parent.mkdir(parents=True, exist_ok=True)
    master_coding.path(SID).write_text(json.dumps({"at": 1.0, "reason": "blockers"}))
    if sustained:
        _sustain(store)
    blocker_window.pretool("Read", {}, SID)
    assert not master_coding.is_open(SID)


def test_an_operator_opened_window_is_never_auto_closed(store, master):
    master_coding.observe(SID, "allow-master-coding", typed=True)
    blocker_window.pretool("Read", {}, SID)
    assert master_coding.is_open(SID)
    assert not master_coding.opened_for_blockers(SID)


def test_an_operator_opened_window_stays_marked_as_the_operators_even_while_sustained(store, master):
    master_coding.observe(SID, "allow-master-coding", typed=True)
    _sustain(store)
    blocker_window.pretool("Read", {}, SID)
    assert master_coding.is_open(SID)
    assert not master_coding.opened_for_blockers(SID)


def test_the_notice_fires_at_most_once_a_minute(store, master):
    _sustain(store)
    notice, _ = blocker_window.pretool("Read", {}, SID)
    assert notice == blocker_window.NOTICE.format(slug=SLUG, categories="cat for 60 minutes")
    notice, _ = blocker_window.pretool("Read", {}, SID)
    assert notice is None


def test_describe_floors_the_minutes(store):
    blockers.record(store, SLUG, "cat", "d", 30_000)
    blockers.record(store, SLUG, "cat", "d", 120_000)
    found = blockers.active(store, SLUG, 120_000)
    assert blocker_window._describe(found) == "cat for 1 minutes"


def test_describe_uses_60000_ms_per_minute(store):
    blockers.record(store, SLUG, "cat", "d", 0)
    blockers.record(store, SLUG, "cat", "d", 60_000)
    found = blockers.active(store, SLUG, 60_000)
    assert blocker_window._describe(found) == "cat for 1 minutes"


def test_describe_joins_multiple_categories_with_a_comma(store):
    blockers.record(store, SLUG, "alpha", "d", 0)
    blockers.record(store, SLUG, "beta", "d", 0)
    found = blockers.active(store, SLUG, 0)
    assert blocker_window._describe(found) == "alpha for 0 minutes, beta for 0 minutes"


def test_slug_defaults_to_empty_string(monkeypatch):
    monkeypatch.setattr(master_coding, "seat", lambda session_id: {})
    assert blocker_window._slug(SID) == ""


def test_now_ms_combines_seconds_and_microseconds():
    class _Redis:
        def time(self):
            return (1000, 500000)

    class _Store:
        redis = _Redis()

    assert blocker_window._now_ms(cast(RedisStore, _Store())) == 1_000_500


@pytest.mark.feature("panic-master-keeps-every-tool")
def test_the_blocker_window_denies_the_master_nothing_while_blockers_sustain(store, master):
    _sustain(store)
    for tool, tool_input in (
        ("Bash", {"command": "echo hi"}),
        ("Bash", {"command": "cd /w && python -m scripts.ci_prepush && git push"}),
        ("Bash", {"command": "kubectl -n ns logs deploy/x"}),
        ("Bash", {"command": "systemctl --user status x.service"}),
        ("Bash", {"command": "agentihooks run-in-terminal 'make' --dir /w"}),
        ("Write", {"file_path": "/home/me/scratchpad/notes.md"}),
        ("Edit", {}),
        ("Monitor", {"command": "gh pr checks 1"}),
        ("WebFetch", {}),
    ):
        _, block = blocker_window.pretool(tool, tool_input, SID)
        assert block is None, f"{tool} {tool_input} was blocked"
    assert not master_coding.is_open(SID)


def test_a_store_failure_fails_open(master, monkeypatch):
    from scripts.storage.errors import StoreError

    def broken(environ=None):
        raise StoreError("down")

    monkeypatch.setattr("scripts.swarm.store.redis_client", broken)
    assert blocker_window.pretool("Bash", {"command": "echo hi"}, SID) == (None, None)


@pytest.mark.feature("panic-master-keeps-every-tool")
def test_checked_never_denies_the_master_and_notes_the_notice_kwargs(store, master, monkeypatch):
    captured = {}
    monkeypatch.setattr("hooks.common.inject_context", lambda *args, **kwargs: captured.update(kwargs))
    _sustain(store)
    block = blocker_window.checked({"tool_name": "Bash", "tool_input": {"command": "echo hi"}, "session_id": SID})
    assert block is None
    assert captured == {"also_log": False, "skip_compression": True, "kind": "alert"}


def test_opened_for_blockers_is_false_when_unset(master):
    assert master_coding.opened_for_blockers(SID) is False


def test_checked_calls_pretool_with_the_payloads_fields(monkeypatch):
    captured = {}

    def fake_pretool(tool_name, tool_input, session_id, cwd):
        captured.update(tool_name=tool_name, tool_input=tool_input, session_id=session_id, cwd=cwd)
        return None, None

    monkeypatch.setattr(blocker_window, "pretool", fake_pretool)
    blocker_window.checked({"tool_name": "Edit", "tool_input": {"file_path": "x"}, "session_id": SID, "cwd": "/work"})
    assert captured == {"tool_name": "Edit", "tool_input": {"file_path": "x"}, "session_id": SID, "cwd": "/work"}


def test_checked_defaults_missing_payload_fields(monkeypatch):
    captured = {}

    def fake_pretool(tool_name, tool_input, session_id, cwd):
        captured.update(tool_name=tool_name, tool_input=tool_input, session_id=session_id, cwd=cwd)
        return None, None

    monkeypatch.setattr(blocker_window, "pretool", fake_pretool)
    blocker_window.checked({})
    assert captured == {"tool_name": "", "tool_input": {}, "session_id": "", "cwd": ""}


def test_checked_injects_the_notice_text(store, master, monkeypatch):
    captured = []
    monkeypatch.setattr("hooks.common.inject_context", lambda *args, **kwargs: captured.append(args))
    _sustain(store)
    blocker_window.checked({"tool_name": "Read", "tool_input": {}, "session_id": SID})
    assert len(captured) == 1
    assert captured[0][0].startswith(f"BLOCKER QUEUE on swarm {SLUG}: cat for 60 minutes")
