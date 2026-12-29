"""The shared MCP server restarts only when what it runs changed on disk, and status names the file it read."""

import json
import sys
import threading
import urllib.request
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from hooks.mcp import _current
from scripts import install, mcp_daemon
from tests.test_mcp_http import loaded_file, state, url

__all__ = ["loaded_file", "state", "url"]

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]

CURRENT: dict[str, Any] = {"python": "/tool/python", "transport": "streamable-http", "root": "/", "changed": []}


@pytest.fixture
def answer(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    """A supervised server whose state answer the test edits; an empty answer is a server without the question."""
    body = dict(CURRENT)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200 if body and self.path == mcp_daemon.STATE_PATH else 404)
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())

        def log_message(self, format: str, *args: Any) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("AGENTIHOOKS_MCP_SUPERVISOR", "pidfile")
    monkeypatch.setenv("MCP_HOST", "127.0.0.1")
    monkeypatch.setenv("MCP_PORT", str(server.server_port))
    monkeypatch.setattr(mcp_daemon, "_already_running", lambda: True)
    yield body
    server.shutdown()
    server.server_close()


def _is_current() -> bool:
    return mcp_daemon.serves_current("streamable-http", "/tool/python", "/")


@pytest.mark.feature("mcp-server-restarts-on-change")
def test_a_server_that_reports_no_change_is_current(answer: dict[str, Any]) -> None:
    assert _is_current()


@pytest.mark.feature("mcp-server-restarts-on-change")
@pytest.mark.parametrize(
    "difference",
    [{"changed": ["hooks.mcp.plans"]}, {"python": "/shared/python"}, {"transport": "sse"}, {"root": "/old"}],
)
def test_a_server_that_runs_anything_else_is_not_current(answer: dict[str, Any], difference: dict[str, Any]) -> None:
    answer.update(difference)
    assert not _is_current()


@pytest.mark.feature("mcp-server-restarts-on-change")
def test_a_server_from_before_the_question_is_not_current(answer: dict[str, Any]) -> None:
    answer.clear()
    assert not _is_current()


@pytest.mark.feature("mcp-server-restarts-on-change")
def test_a_server_nobody_supervises_is_not_current(answer: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mcp_daemon, "_already_running", lambda: False)
    assert not _is_current()


@pytest.mark.feature("mcp-server-restarts-on-change")
@pytest.mark.parametrize(("current", "restarts"), [(True, 0), (False, 1)])
def test_init_restarts_the_server_only_when_it_is_not_current(
    monkeypatch: pytest.MonkeyPatch, current: bool, restarts: int
) -> None:
    asked: list[bool] = []

    def ensure_running(transport: str, python: str, cwd: str, *, restart: bool) -> SimpleNamespace:
        asked.append(restart)
        return SimpleNamespace(running=True, backend="pidfile", pid=1, detail="ok")

    monkeypatch.setattr(install, "_resolve_server_python", lambda: Path("/tool/python"))
    monkeypatch.setattr(mcp_daemon, "serves_current", lambda *_a: current)
    monkeypatch.setattr(mcp_daemon, "ensure_running", ensure_running)
    install._ensure_mcp_daemon("streamable-http")  # pyright: ignore[reportPrivateUsage]
    assert asked == [True] * restarts


@pytest.mark.feature("mcp-server-restarts-on-change")
def test_the_running_server_reports_its_launch_and_a_changed_setting(url: str, state: Path) -> None:
    def ask() -> dict[str, Any]:
        with urllib.request.urlopen(url.removesuffix("/mcp") + mcp_daemon.STATE_PATH, timeout=30) as reply:
            return json.load(reply)

    root = str(Path(__file__).resolve().parents[1])
    launch = {"python": sys.executable, "transport": "streamable-http", "root": root}
    assert ask() == {**launch, "changed": []}
    (state / "extra.env").write_text("MCP_CATEGORIES=channels\n")
    assert ask() == {**launch, "changed": ["settings"]}


@pytest.mark.feature("mcp-server-restarts-on-change")
def test_code_rewritten_since_the_start_and_a_new_package_version_count_as_changed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    versions = {"fastmcp": "4.2.11"}
    monkeypatch.setattr(_current, "_packages", lambda: dict(versions))
    report = _current.watch("streamable-http")
    versions["fastmcp"] = "4.3.0"
    monkeypatch.setattr(_current, "STARTED", float("inf"))
    assert report()["changed"] == ["packages"]
    monkeypatch.setattr(_current, "STARTED", 0.0)
    assert "hooks.mcp._current" in report()["changed"]


@pytest.mark.feature("mcp-server-lean-start")
def test_packages_count_as_changed_by_their_folder_names_and_our_own_version_does_not(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.syspath_prepend(str(tmp_path))
    kept = tmp_path / "some_client-1.0.dist-info"
    kept.mkdir()
    report = _current.watch("streamable-http")

    def changed() -> bool:
        return "packages" in report()["changed"]

    (tmp_path / "agentihooks-9.9.dist-info").mkdir()
    (tmp_path / "some_client").mkdir()
    assert not changed()
    upgraded = kept.rename(tmp_path / "some_client-1.1.dist-info")
    assert changed()
    upgraded.rename(kept)
    assert not changed()
    kept.rmdir()
    assert changed()


@pytest.mark.feature("mcp-server-restarts-on-change")
def test_status_names_the_client_file_it_read(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    home = tmp_path / "seat"
    home.mkdir()
    (home / ".claude.json").write_text(json.dumps({"mcpServers": {"agentihooks": {"command": "python"}}}))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    text = mcp_daemon.format_status(mcp_daemon.status())
    assert f"{home / '.claude.json'} still holds a stdio command entry" in text
    assert "~/.claude.json" not in text
