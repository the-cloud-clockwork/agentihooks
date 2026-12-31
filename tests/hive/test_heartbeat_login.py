import json
import os
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

from scripts.hive import daemon

pytestmark = pytest.mark.feature("hive-beat-no-claude")


@pytest.fixture
def login(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(daemon, "_CLAUDE_STATUS", None, raising=False)
    path = tmp_path / ".credentials.json"
    path.touch()
    return path


@pytest.fixture
def question(monkeypatch: pytest.MonkeyPatch) -> Mock:
    run = Mock(return_value=Mock(returncode=0, stdout=json.dumps({"loggedIn": True, "authMethod": "claude.ai"})))
    monkeypatch.setattr(daemon.subprocess, "run", run)
    return run


def rows(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    monkeypatch.setattr(daemon.balancer, "cached_observations", lambda **kw: [])
    monkeypatch.setattr(daemon.balancer, "discover_credentials", lambda env: [])
    monkeypatch.setattr(daemon, "_claude_snapshots", lambda observed: None)
    monkeypatch.setattr(daemon, "_native_accounts", lambda env, observed: [])
    monkeypatch.setattr(daemon.codex_router, "accounts", lambda env: [])
    monkeypatch.setattr(daemon.codex_router, "quotas", lambda pool, env: {})
    return daemon._subscriptions({}, {"claude": {}}, 0)[0]


@pytest.mark.feature("hive-beat-no-claude")
def test_unchanged_login_starts_no_claude_on_second_beat(
    login: Path, question: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert rows(monkeypatch) == rows(monkeypatch)
    assert question.call_count == 1
    assert question.call_args.args[0] == ["claude", "auth", "status", "--json"]


@pytest.mark.feature("hive-beat-no-claude")
def test_no_login_file_starts_no_process(login: Path, question: Mock) -> None:
    login.unlink()
    assert daemon.claude_signed_in() is False
    assert daemon.claude_signed_in() is False
    question.assert_not_called()


@pytest.mark.parametrize("change", ["time", "size", "inode"])
@pytest.mark.feature("hive-beat-no-claude")
def test_changed_metadata_asks_once(login: Path, question: Mock, change: str) -> None:
    assert daemon.claude_signed_in() is True
    before = login.stat()
    if change == "time":
        os.utime(login, ns=(before.st_atime_ns, before.st_mtime_ns + 1))
    elif change == "size":
        login.write_bytes(b"not a login")
        os.utime(login, ns=(before.st_atime_ns, before.st_mtime_ns))
    else:
        replacement = login.with_name("replacement")
        replacement.touch()
        os.utime(replacement, ns=(before.st_atime_ns, before.st_mtime_ns))
        replacement.replace(login)
    assert daemon.claude_signed_in() is True
    assert daemon.claude_signed_in() is True
    assert question.call_count == 2


@pytest.mark.parametrize(
    ("code", "answer", "interactive"),
    [
        (0, {"loggedIn": True, "authMethod": "claude.ai"}, True),
        (1, {"loggedIn": False, "authMethod": "none"}, False),
        (0, {"loggedIn": True, "authMethod": "api_key"}, False),
    ],
)
@pytest.mark.feature("hive-beat-no-claude")
def test_cached_answers_preserve_interactive_row(
    login: Path, question: Mock, monkeypatch: pytest.MonkeyPatch, code: int, answer: dict, interactive: bool
) -> None:
    question.return_value = Mock(returncode=code, stdout=json.dumps(answer))
    for _ in range(3):
        found = rows(monkeypatch)
        assert found == (
            [{"harness": "claude", "account": "unrouted", "kind": "interactive", "cap": 0}] if interactive else []
        )
    assert question.call_count == 1


@pytest.mark.parametrize(
    "failure",
    [
        FileNotFoundError(),
        subprocess.TimeoutExpired("claude", 5),
        Mock(returncode=1, stdout="unavailable"),
        Mock(returncode=0, stdout="[]"),
        Mock(returncode=0, stdout="{}"),
    ],
)
@pytest.mark.feature("hive-beat-no-claude")
def test_failed_questions_retry_only_after_ten_minutes(
    login: Path, question: Mock, monkeypatch: pytest.MonkeyPatch, failure: object
) -> None:
    now = [0.0]
    monkeypatch.setattr(daemon.time, "monotonic", lambda: now[0])
    question.side_effect = [failure, Mock(returncode=0, stdout='{"loggedIn":true,"authMethod":"claude.ai"}')]
    assert daemon.claude_signed_in() is False
    now[0] = 599.999
    assert daemon.claude_signed_in() is False
    assert question.call_count == 1
    now[0] = 600
    assert daemon.claude_signed_in() is True
    assert question.call_count == 2


@pytest.mark.feature("hive-beat-no-claude")
def test_missing_login_discards_old_answer(login: Path, question: Mock) -> None:
    assert daemon.claude_signed_in() is True
    login.unlink()
    assert daemon.claude_signed_in() is False
    login.touch()
    assert daemon.claude_signed_in() is True
    assert question.call_count == 2
