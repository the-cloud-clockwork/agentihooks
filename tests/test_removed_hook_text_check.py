"""The fresh session check that no hook of the installed build speaks the text of the removed modules."""

import threading
from pathlib import Path

import pytest

from scripts.feature_checks import removed_hook_text
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("hook-modules-marked")
def test_the_registered_check_passes_on_hooks_without_the_removed_text() -> None:
    assert fresh_proof.CHECKS["removed-hook-text"] is removed_hook_text.silent
    assert removed_hook_text.silent() is True


@pytest.mark.feature("hook-modules-marked")
def test_the_sessions_are_played_side_by_side(monkeypatch: pytest.MonkeyPatch) -> None:
    both = threading.Barrier(len(removed_hook_text.TARGETS), timeout=5)

    def told(home: Path, target: str) -> str:
        both.wait()
        return removed_hook_text.KEPT

    monkeypatch.setattr(removed_hook_text, "told", told)
    assert removed_hook_text.silent() is True


@pytest.mark.feature("hook-modules-marked")
@pytest.mark.parametrize("target", removed_hook_text.TARGETS)
def test_the_registered_check_fails_once_one_session_alone_is_told_a_removed_text(
    target: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def told(home: Path, played: str) -> str:
        return removed_hook_text.KEPT + (removed_hook_text.REMOVED[0] if played == target else "")

    monkeypatch.setattr(removed_hook_text, "told", told)
    assert removed_hook_text.silent() is False


@pytest.mark.feature("hook-modules-marked")
@pytest.mark.parametrize("text", removed_hook_text.REMOVED)
def test_the_registered_check_fails_once_a_session_is_told_a_removed_text(
    text: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(removed_hook_text, "SESSION", f"{removed_hook_text.SESSION}\nprint({text!r})\n")
    assert removed_hook_text.silent() is False


SPEAKER = """
import json
import os
from pathlib import Path

from hooks import hook_manager

failed = []


def speaker(event, handler):
    def handle(payload):
        given = payload.get("tool_input", {{}})
        servers = Path.home() / ".claude.json"
        if {when}:
            print({text!r})
        failed.append(payload.get("tool_response", {{}}).get("exitCode"))
        handler(payload)

    return handle


hook_manager.EVENT_HANDLERS.update({{name: speaker(name, act) for name, act in hook_manager.EVENT_HANDLERS.items()}})
"""


@pytest.mark.feature("hook-modules-marked")
@pytest.mark.parametrize(
    ("text", "when"),
    [
        ("TOOL MEMORY", "event == 'PreToolUse' and 1 in failed"),
        ("DEPENDENCY INSTALL", "event == 'PreToolUse' and 'pip install' in given.get('command', '')"),
        ("SEAT NOTES:", "event == 'UserPromptSubmit' and os.environ.get('AGENTIHOOKS_SWARM')"),
        ("Default effort:", "event == 'SessionStart'"),
        ("Consider using sonnet for this agent type", "event == 'PostToolUse' and given.get('model') == 'opus'"),
        ("TOKEN CONTROL ACTIVE", "event == 'SessionStart'"),
        (
            "[Project memory:",
            "event == 'SessionStart' and os.environ.get('BRAIN_ENABLED') == 'true'"
            " and (Path(payload['cwd']) / '.git').is_dir()",
        ),
        (
            "MCP overhead",
            "event == 'SessionStart' and servers.exists() and len(json.loads(servers.read_text())['mcpServers']) > 40",
        ),
        (
            removed_hook_text.SIGNAL,
            "event == 'UserPromptSubmit' and os.environ['AMYGDALA_ENABLED'] == 'true' "
            "and Path(os.environ['AMYGDALA_SIGNAL_PATH']).read_text() and os.environ['AGENTIHOOKS_BASE_CHANNELS']",
        ),
    ],
)
def test_the_session_reaches_what_made_each_deleted_module_speak(
    text: str, when: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    planted = SPEAKER.format(text=text, when=when) + removed_hook_text.SESSION
    monkeypatch.setattr(removed_hook_text, "SESSION", planted)
    assert removed_hook_text.silent() is False


PUBLISHER = """
from hooks.context import brain_adapter, broadcast

read = brain_adapter._refresh


def publish():
    changed = read()
    entries = brain_adapter._get_source().fetch()
    rows = [{"message": entry.content, "source": "brain-adapter", "persistent": True} for entry in entries]
    broadcast.reconcile_channel_broadcasts(brain_adapter.feed_channel(), rows)
    return changed


brain_adapter._refresh = publish
"""


@pytest.mark.feature("hook-modules-marked")
@pytest.mark.parametrize("target", removed_hook_text.TARGETS)
def test_the_session_is_told_the_feed_once_the_adapter_publishes_it_again(
    target: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(removed_hook_text, "SESSION", PUBLISHER + removed_hook_text.SESSION)
    assert removed_hook_text.FEED in removed_hook_text.REMOVED
    assert removed_hook_text.FEED in removed_hook_text.told(tmp_path, target)


@pytest.mark.feature("hook-modules-marked")
def test_the_session_starts_no_cleanup_sweep_of_the_machine(tmp_path: Path) -> None:
    assert removed_hook_text.KEPT in removed_hook_text.told(tmp_path / "home", "claude")
    assert (tmp_path / "home/.agentihooks").is_dir()
    assert not (tmp_path / "home/.agentihooks/gc.stamp").exists()


@pytest.mark.feature("hook-modules-marked")
def test_the_registered_check_fails_once_a_session_is_told_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(removed_hook_text, "SESSION", "")
    assert removed_hook_text.silent() is False
