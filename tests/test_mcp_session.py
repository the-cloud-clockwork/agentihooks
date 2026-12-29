"""Tests for caller-session resolution in the agentihooks MCP tools.

The precedence here is what makes the tools correct under a shared network
server: an explicit argument is the only identity a daemon serving many
sessions from one process can trust.
"""

import os
from collections.abc import Callable

import pytest

from tests.mcp_doubles import serve as serve

# build_server loads the MCP SDK, so hooks.mcp is imported inside the tests and one worker runs every file that loads it.
pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]


def resolve_session_id(*args):
    from hooks.mcp._session import resolve_session_id

    return resolve_session_id(*args)


def set_env_fallback_allowed(allowed):
    from hooks.mcp._session import set_env_fallback_allowed

    set_env_fallback_allowed(allowed)


_ENV_VARS = ("CLAUDE_CODE_SESSION_ID", "CLAUDE_SESSION_ID")


@pytest.fixture(autouse=True)
def _clear_session_env(monkeypatch):
    for var in _ENV_VARS:
        monkeypatch.delenv(var, raising=False)
    set_env_fallback_allowed(True)
    yield
    set_env_fallback_allowed(True)


class TestResolveSessionId:
    def test_explicit_wins_over_both_env_vars(self, monkeypatch):
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "from-env")
        monkeypatch.setenv("CLAUDE_SESSION_ID", "legacy-env")

        assert resolve_session_id("explicit-id") == "explicit-id"

    def test_falls_back_to_claude_code_session_id(self, monkeypatch):
        """This is the var Claude Code sets in the processes of its session."""
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "from-env")

        assert resolve_session_id() == "from-env"

    def test_claude_code_session_id_beats_legacy_name(self, monkeypatch):
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "real")
        monkeypatch.setenv("CLAUDE_SESSION_ID", "legacy")

        assert resolve_session_id() == "real"

    def test_legacy_name_still_honoured_when_alone(self, monkeypatch):
        monkeypatch.setenv("CLAUDE_SESSION_ID", "legacy")

        assert resolve_session_id() == "legacy"

    def test_returns_empty_when_nothing_resolves(self):
        assert resolve_session_id() == ""

    def test_empty_explicit_is_not_treated_as_an_answer(self, monkeypatch):
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "from-env")

        assert resolve_session_id("") == "from-env"


class TestEnvFallbackDisabled:
    """What a network daemon must do.

    A daemon inherits CLAUDE_CODE_SESSION_ID from whatever shell started it. If
    the env fallback stayed on, an omitted argument would not fail — it would
    resolve to that shell's session and write another agent's state. Observed
    for real before this guard existed.
    """

    def test_env_is_ignored_when_fallback_disabled(self, monkeypatch):
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "the-launching-shells-session")
        set_env_fallback_allowed(False)

        assert resolve_session_id() == ""

    def test_explicit_still_resolves_when_fallback_disabled(self, monkeypatch):
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "the-launching-shells-session")
        set_env_fallback_allowed(False)

        assert resolve_session_id("real-caller") == "real-caller"


class TestServeSetsFallbackPolicy:
    """serve decides the policy once, so tool bodies never branch."""

    def test_building_a_server_keeps_the_env_fallback(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from hooks.mcp import build_server

        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "own-session")
        build_server()

        assert resolve_session_id() == "own-session"

    @pytest.mark.parametrize("transport", ["http", "sse", "streamable-http", "streamable_http"])
    def test_serving_drops_the_identity_of_the_shell_that_started_it(
        self, monkeypatch: pytest.MonkeyPatch, transport: str, serve: Callable[[], None]
    ) -> None:
        from fastmcp import FastMCP

        from hooks.mcp import http_binding

        runs = []
        monkeypatch.setattr(FastMCP, "run", lambda self, **options: runs.append(options))
        monkeypatch.setenv("MCP_TRANSPORT", transport)
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "inherited-from-shell")
        monkeypatch.setenv("AGENTIHOOKS_SWARM", "shells-swarm")
        serve()

        assert resolve_session_id() == ""
        assert not {"CLAUDE_CODE_SESSION_ID", "AGENTIHOOKS_SWARM"} & os.environ.keys()
        assert runs == [{"transport": "http", "show_banner": False, **http_binding()}]
