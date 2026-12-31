"""The fresh session check that no hook of the installed build speaks the text of the removed modules."""

import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from scripts.feature_checks import removed_hook_text
from scripts.swarm import fresh_proof

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("removed_hook_text")]


def told_together(home: Path) -> dict[str, str]:
    targets = removed_hook_text.TARGETS
    with ThreadPoolExecutor(len(targets)) as pool:
        texts = pool.map(removed_hook_text.told, [home / target for target in targets], targets)
        return dict(zip(targets, texts, strict=True))


@pytest.fixture(scope="module")
def clean_sessions(tmp_path_factory: pytest.TempPathFactory) -> dict[str, tuple[str, Path]]:
    home = tmp_path_factory.mktemp("removed-hook-clean")
    return {target: (text, home / target) for target, text in told_together(home).items()}


@pytest.fixture(scope="module")
def removed_sessions(tmp_path_factory: pytest.TempPathFactory) -> dict[str, str]:
    home = tmp_path_factory.mktemp("removed-hook-text")
    with pytest.MonkeyPatch.context() as patch:
        prints = "".join(f"\nprint({text!r})" for text in removed_hook_text.REMOVED)
        patch.setattr(removed_hook_text, "SESSION", removed_hook_text.SESSION + prints)
        return told_together(home)


@pytest.fixture(scope="module")
def planted_sessions(tmp_path_factory: pytest.TempPathFactory) -> dict[str, str]:
    home = tmp_path_factory.mktemp("removed-hook-planted")
    planted = "".join(SPEAKER.format(text=text, when=when) for text, when in SPEAKERS)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(removed_hook_text, "SESSION", planted + PUBLISHER + removed_hook_text.SESSION)
        return told_together(home)


@pytest.mark.feature("hook-modules-marked")
def test_the_registered_check_passes_on_hooks_without_the_removed_text(
    clean_sessions: dict[str, tuple[str, Path]], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert fresh_proof.CHECKS["removed-hook-text"] is removed_hook_text.silent
    monkeypatch.setattr(removed_hook_text, "told", lambda home, target: clean_sessions[target][0])
    assert removed_hook_text.silent() is True


def start_text(target: str) -> str:
    return removed_hook_text.KEPT + removed_hook_text.RULE * removed_hook_text.BANNERS[target]


@pytest.mark.feature("hook-modules-marked")
def test_the_sessions_are_played_side_by_side(monkeypatch: pytest.MonkeyPatch) -> None:
    both = threading.Barrier(len(removed_hook_text.TARGETS), timeout=5)

    def told(home: Path, target: str) -> str:
        both.wait()
        return start_text(target)

    monkeypatch.setattr(removed_hook_text, "told", told)
    assert removed_hook_text.silent() is True


@pytest.mark.feature("hook-modules-marked")
@pytest.mark.parametrize(("target", "starts"), [("claude", 1), ("codex", 0), ("codex", 1), ("codex", 3)])
def test_the_registered_check_fails_once_the_project_banner_comes_to_claude_or_not_once_a_start(
    target: str, starts: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    def told(home: Path, played: str) -> str:
        return removed_hook_text.KEPT + removed_hook_text.RULE * starts if played == target else start_text(played)

    monkeypatch.setattr(removed_hook_text, "told", told)
    assert removed_hook_text.silent() is False


@pytest.mark.feature("hook-modules-marked")
@pytest.mark.parametrize("target", removed_hook_text.TARGETS)
def test_the_registered_check_fails_once_one_session_alone_is_told_a_removed_text(
    target: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def told(home: Path, played: str) -> str:
        return start_text(played) + (removed_hook_text.REMOVED[0] if played == target else "")

    monkeypatch.setattr(removed_hook_text, "told", told)
    assert removed_hook_text.silent() is False


@pytest.mark.feature("hook-modules-marked")
@pytest.mark.parametrize("text", removed_hook_text.REMOVED)
def test_the_registered_check_fails_once_a_session_is_told_a_removed_text(
    text: str,
    clean_sessions: dict[str, tuple[str, Path]],
    removed_sessions: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for output in removed_sessions.values():
        assert text in output
    monkeypatch.setattr(removed_hook_text, "told", lambda home, target: clean_sessions[target][0] + text)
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


SPEAKERS = [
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
]


@pytest.mark.feature("hook-modules-marked")
@pytest.mark.parametrize(("text", "when"), SPEAKERS)
def test_the_session_reaches_what_made_each_deleted_module_speak(
    text: str, when: str, planted_sessions: dict[str, str]
) -> None:
    for output in planted_sessions.values():
        assert removed_hook_text.KEPT in output
        assert text in output


PUBLISHER = """
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from hooks.connectors.contract import Block, Event


def publish(event: Event) -> list[Block]:
    feed = Path.home() / ".agentihooks" / "brain-feed" / "arcs.md"
    return [Block(feed.read_text(encoding="utf-8"))]


os.environ["AGENTIHOOKS_CONNECTORS"] = "feed-publisher"
patch("hooks.connectors.discovery.load", return_value=SimpleNamespace(every=0, start=publish)).start()
"""


@pytest.mark.feature("hook-modules-marked")
@pytest.mark.parametrize("target", removed_hook_text.TARGETS)
def test_the_session_is_told_the_feed_once_the_connector_publishes_it_again(
    target: str, planted_sessions: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert removed_hook_text.FEED in removed_hook_text.REMOVED
    assert planted_sessions[target].count(removed_hook_text.FEED) == 2
    monkeypatch.setattr(removed_hook_text, "told", lambda home, played: planted_sessions[played])
    assert removed_hook_text.silent() is False


@pytest.mark.feature("hook-modules-marked")
def test_the_session_starts_no_cleanup_sweep_of_the_machine(clean_sessions: dict[str, tuple[str, Path]]) -> None:
    output, home = clean_sessions["claude"]
    assert removed_hook_text.KEPT in output
    assert (home / ".agentihooks").is_dir()
    assert not (home / ".agentihooks/gc.stamp").exists()


@pytest.mark.feature("hook-modules-marked")
def test_the_registered_check_fails_once_a_session_is_told_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(removed_hook_text, "SESSION", "")
    assert removed_hook_text.silent() is False
