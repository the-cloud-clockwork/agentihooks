"""A rules refresh sends a disclosed home a short notice, tells the MCP server to read again, and leaves inline homes be."""

import argparse
import json
import shlex
import shutil
import threading
import urllib.request
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest

from hooks.context import rules_refresh
from scripts import mcp_daemon
from tests.profiles.doctrine_world import disclose
from tests.profiles.doctrine_world import doctrine_world as doctrine_world
from tests.profiles.test_disclosure import disclosed as disclosed
from tests.profiles.test_native_install import _install, _persona
from tests.profiles.test_native_install import machine as machine
from tests.test_mcp_http import state, url
from tests.test_profile_render import _commit
from tests.test_profile_render import world as world

__all__ = ["state", "url"]

pytestmark = pytest.mark.xdist_group("mcp-sdk")


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """A server that notes the path of each POST and answers only the reload."""
    asked: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            asked.append(self.path)
            self.send_response(200 if self.path == "/agentihooks/reload" else 404)
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, format: str, *args: Any) -> None:
            pass

    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    monkeypatch.setenv("MCP_HOST", "127.0.0.1")
    monkeypatch.setenv("MCP_PORT", str(httpd.server_port))
    yield asked
    httpd.shutdown()
    httpd.server_close()


def _refresh(machine: Any) -> None:
    machine._cmd_refresh_rules(argparse.Namespace(profile="", clear=False, dry_run=False))


def _told(capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, home: Path) -> str:
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    capsys.readouterr()
    rules_refresh.maybe_inject("s1")
    return capsys.readouterr().out


@pytest.fixture
def heard_after(
    machine: Any,
    disclosed: Path,
    doctrine_world: dict[str, Path],
    server: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> Callable[..., bool]:
    """Whether the live session s1 is told of a refresh, once each change of the shared rules is made to their first
    text."""
    monkeypatch.setattr("hooks.context.broadcast._load_sessions", lambda: {"s1": {"status": "alive"}})
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(disclosed))
    shared = doctrine_world["bundle"] / ".claude" / "CLAUDE.md"
    first = shared.read_text()

    def heard(marker: str = "ICON", home: Path = disclosed) -> bool:
        text = first.replace("ICON", marker)
        if text != shared.read_text():
            shared.write_text(text)
            _commit(doctrine_world["bundle"], "rules changed")
        _refresh(machine)
        return "=== PROFILE RELOADED ===" in _told(capsys, monkeypatch, home)

    return heard


@pytest.mark.feature("profile-reload-notice")
def test_a_disclosed_home_gets_a_short_notice(disclosed: Path) -> None:
    notice = rules_refresh.home_rules(disclosed)
    assert len(notice) < 1_000
    assert str(disclosed) in notice
    assert "SECURITY FLOOR MARKER" not in notice


@pytest.mark.feature("profile-reload-notice")
def test_a_home_below_a_long_path_gets_the_whole_instruction_within_the_limit(disclosed: Path, tmp_path: Path) -> None:
    home = tmp_path / ("a long folder name " * 10).strip() / "claude"
    shutil.copytree(disclosed, home)
    notice = rules_refresh.home_rules(home)
    assert len(notice) < 1_000
    assert shlex.quote(str(home)) in notice
    assert "Read CLAUDE.md of that home again before the next change" in notice
    assert "agentihooks doctrine read <id> --home <that home>" in notice
    assert "agentihooks doctrine index --home <that home>" in notice


@pytest.mark.feature("profile-reload-notice")
def test_an_inline_home_keeps_its_whole_text(doctrine_world: dict[str, Path]) -> None:
    from scripts.profiles import render

    home = render.render_claude("engineer")
    assert home is not None
    text = rules_refresh.home_rules(home)
    assert text.startswith("=== PROFILE RULES REFRESH ===")
    assert (home / "CLAUDE.md").read_text() in text


@pytest.mark.feature("profile-reload-notice")
def test_refresh_rules_renders_the_home_and_tells_each_session_once(
    machine: Any,
    disclosed: Path,
    doctrine_world: dict[str, Path],
    server: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr("hooks.context.broadcast._load_sessions", lambda: {"s1": {"status": "alive"}})
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(disclosed))
    _refresh(machine)

    told = _told(capsys, monkeypatch, disclosed)
    current = rules_refresh.current_home(disclosed)
    assert current.resolve() != disclosed
    assert "=== PROFILE RELOADED ===" in told and str(current) in told
    assert "SECURITY FLOOR MARKER" not in told
    assert _told(capsys, monkeypatch, disclosed) == ""
    assert server == [mcp_daemon.RELOAD_PATH]


@pytest.mark.feature("profile-reload-notice")
def test_a_session_is_told_of_each_content_of_its_home_once(
    machine: Any,
    disclosed: Path,
    doctrine_world: dict[str, Path],
    server: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr("hooks.context.broadcast._load_sessions", lambda: {"s1": {"status": "alive"}})
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(disclosed))
    bundle = doctrine_world["bundle"]
    shared = bundle / ".claude" / "CLAUDE.md"
    skill = doctrine_world["profiles"] / "engineer" / ".claude" / "skills" / "eng-skill" / "SKILL.md"
    changes = {
        "a rule": (shared, shared.read_text().replace("ICON", "ICON CHANGED")),
        "a skill": (skill, skill.read_text() + "\nOne more step.\n"),
        "no text of a profile": (bundle / "notes.txt", "nothing a session reads"),
    }
    heard: list[bool] = []
    for change in ("", "", "a rule", "", "no text of a profile", "a skill", ""):
        if change:
            file, text = changes[change]
            file.write_text(text)
            _commit(bundle, change)
        _refresh(machine)
        heard.append("=== PROFILE RELOADED ===" in _told(capsys, monkeypatch, disclosed))

    assert heard == [True, False, True, False, False, True, False]


@pytest.mark.feature("profile-reload-notice")
@pytest.mark.parametrize("source", ["startup", "clear", "fork", "compact", "resume"])
def test_a_session_is_not_told_of_the_text_it_started_on(heard_after: Callable[..., bool], source: str) -> None:
    from hooks import hook_manager

    hook_manager.on_session_start({"session_id": "s1", "source": source})

    heard = [heard_after(marker) for marker in ("ICON", "ICON CHANGED", "ICON CHANGED", "ICON")]
    assert heard == [False, True, False, True]


@pytest.mark.feature("profile-reload-notice")
@pytest.mark.parametrize(("source", "again"), [("compact", True), ("resume", False)])
def test_a_compacted_session_is_told_again(heard_after: Callable[..., bool], source: str, again: bool) -> None:
    from hooks import hook_manager

    hook_manager.on_session_start({"session_id": "s1", "source": "startup"})
    assert heard_after("ICON CHANGED")
    hook_manager.on_session_start({"session_id": "s1", "source": source})

    heard = [heard_after(marker) for marker in ("ICON CHANGED", "ICON TWICE", "ICON TWICE")]
    assert heard == [again, True, False]


@pytest.mark.feature("profile-reload-notice")
def test_a_session_resumed_on_the_newest_home_is_not_told_of_its_text(
    machine: Any,
    heard_after: Callable[..., bool],
    disclosed: Path,
    doctrine_world: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from hooks import hook_manager

    hook_manager.on_session_start({"session_id": "s1", "source": "startup"})
    shared = doctrine_world["bundle"] / ".claude" / "CLAUDE.md"
    shared.write_text(shared.read_text().replace("ICON", "ICON CHANGED"))
    _commit(doctrine_world["bundle"], "rules changed while the session was closed")
    _refresh(machine)
    newest = rules_refresh.current_home(disclosed).resolve()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(newest))
    hook_manager.on_session_start({"session_id": "s1", "source": "resume"})

    heard = [heard_after(marker, newest) for marker in ("ICON CHANGED", "ICON TWICE", "ICON TWICE")]
    assert heard == [False, True, False]


@pytest.mark.feature("profile-reload-notice")
def test_a_start_on_an_unreadable_home_goes_on_and_the_next_refresh_is_told(
    heard_after: Callable[..., bool], disclosed: Path
) -> None:
    from hooks import hook_manager

    (disclosed / "doctrine" / "docs").rename(disclosed / "doctrine" / "gone")
    hook_manager.on_session_start({"session_id": "s1", "source": "startup"})

    assert heard_after()


@pytest.mark.feature("profile-reload-notice")
def test_refresh_rules_compiles_an_installed_home_again(
    machine: Any, doctrine_world: dict[str, Path], server: list[str]
) -> None:
    from scripts.profiles import doctrine

    disclose(doctrine_world["profiles"])
    _install(machine, "claude")
    shared = doctrine_world["bundle"] / ".claude" / "CLAUDE.md"
    shared.write_text(shared.read_text().replace("FLOOR MARKER", "FLOOR CHANGED").replace("ICON", "ICON CHANGED"))
    _refresh(machine)
    assert "SECURITY FLOOR CHANGED" in _persona("claude").read_text()
    assert "ICON CHANGED" in doctrine.read(_persona("claude").parent, "shared/iconography")
    assert server == [mcp_daemon.RELOAD_PATH]


@pytest.mark.feature("profile-reload-notice")
def test_no_server_is_no_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MCP_HOST", "127.0.0.1")
    monkeypatch.setenv("MCP_PORT", "1")
    assert mcp_daemon.reload() is False


@pytest.mark.feature("profile-reload-notice")
def test_a_server_from_before_the_question_counts_as_not_told(
    server: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert mcp_daemon.reload() is True
    monkeypatch.setattr(mcp_daemon, "RELOAD_PATH", "/agentihooks/unknown")
    assert mcp_daemon.reload() is False
    assert server == ["/agentihooks/reload", "/agentihooks/unknown"]


@pytest.mark.feature("profile-reload-notice")
def test_the_running_server_answers_a_reload(url: str) -> None:
    asked = urllib.request.Request(url.removesuffix("/mcp") + mcp_daemon.RELOAD_PATH, data=b"", method="POST")
    with urllib.request.urlopen(asked, timeout=30) as reply:
        assert json.load(reply) == {"changed": False}
