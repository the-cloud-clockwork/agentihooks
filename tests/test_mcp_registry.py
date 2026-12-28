"""Tests for hooks.mcp module."""

import json
from collections.abc import Callable
from contextlib import nullcontext
from typing import Any
from unittest import mock

import pytest

from tests.mcp_doubles import caller_identity_kept, served
from tests.mcp_doubles import serve as serve

# build_server loads the MCP SDK: every file that loads it shares one worker.
pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]

_SESSION_ENV_VARS = ("CLAUDE_CODE_SESSION_ID", "CLAUDE_SESSION_ID")


@pytest.fixture
def tools(monkeypatch):
    """A freshly built server's raw tool callables, keyed by tool name.

    The session-id env vars are cleared so a test that does not set them
    exercises the "nothing resolves" path rather than picking up the developer's
    own session.
    """
    for var in _SESSION_ENV_VARS:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("MCP_CATEGORIES", "all")

    from hooks.mcp import build_server

    return served(build_server())


class TestMCPRegistry:
    """Test MCP tool registry and server building."""

    def test_category_modules_defined(self):
        """CATEGORY_MODULES maps categories to module paths."""
        from hooks.mcp._registry import CATEGORY_MODULES

        assert isinstance(CATEGORY_MODULES, dict)
        assert len(CATEGORY_MODULES) > 0

    def test_known_categories(self) -> None:
        """Only the agentihooks-native categories are registered."""
        from hooks.mcp._registry import CATEGORY_MODULES

        assert set(CATEGORY_MODULES) == {
            "channels",
            "enforcement",
            "conditions",
            "scheduler",
            "recall",
            "sessions",
            "culture",
            "agents",
            "plans",
            "doctrine",
            "disclosure",
            "connectors",
            "workflows",
        }

    def test_the_server_serves_the_scheduler_tools(self, tools):
        assert {
            "timer_add",
            "timer_list",
            "timer_cancel",
            "stopwatch_start",
            "stopwatch_stop",
            "stopwatch_show",
            "cron_add",
            "cron_list",
            "cron_remove",
        } <= set(tools)

    def test_the_server_serves_the_workflow_tools(self, tools):
        assert {
            "workflow_list",
            "workflow_run",
            "workflow_status",
            "workflow_schedule",
            "workflow_unschedule",
        } <= set(tools)

    def test_build_server_callable(self):
        """build_server() is importable and callable."""
        from hooks.mcp import build_server

        assert callable(build_server)

    def test_the_channel_list_counts_messages_per_channel_and_global_ones(
        self, tools: dict[str, Callable[..., str]]
    ) -> None:
        from hooks.context.broadcast import create_broadcast

        for channel, message in (("brain", "one"), ("brain", "two"), ("ops", "three")):
            assert create_broadcast(message, channel=channel, ttl_seconds=3600)
        assert create_broadcast("to every session", ttl_seconds=3600)
        assert json.loads(tools["channel_list"]()) == {
            "success": True,
            "channels": {"brain": 2, "ops": 1},
            "global_messages": 1,
            "total_messages": 4,
        }


class TestTransportResolution:
    """MCP_TRANSPORT selects the transport; anything unrecognised degrades to streamable HTTP."""

    @pytest.mark.parametrize("value", [None, "", "stdio", "STDIO"])
    def test_an_unset_or_retired_transport_serves_streamable_http_in_silence(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], value: str | None
    ) -> None:
        from hooks.mcp import resolve_transport

        if value is None:
            monkeypatch.delenv("MCP_TRANSPORT", raising=False)
        else:
            monkeypatch.setenv("MCP_TRANSPORT", value)
        assert resolve_transport() == "streamable-http"
        assert capsys.readouterr().err == ""

    @pytest.mark.parametrize("value", ["sse", "streamable-http", "SSE", " sse "])
    def test_accepts_valid_transports(self, monkeypatch, value):
        from hooks.mcp import resolve_transport

        monkeypatch.setenv("MCP_TRANSPORT", value)
        assert resolve_transport() == value.strip().lower()

    def test_unknown_value_warns_and_falls_back(self, monkeypatch, capsys):
        """A typo must not take the whole toolbelt offline."""
        from hooks.mcp import resolve_transport

        monkeypatch.setenv("MCP_TRANSPORT", "websocket")
        assert resolve_transport() == "streamable-http"
        assert "websocket" in capsys.readouterr().err


class TestToolFilters:
    def test_allowed_tools_keeps_the_named_tools_of_the_chosen_categories(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from hooks.mcp import build_server, tool_names

        monkeypatch.setenv("ALLOWED_TOOLS", "Channel_List, timer_add")
        assert tool_names(build_server(["channels", "culture"])) == ["channel_list"]

    @pytest.mark.feature("emit-through-inbox")
    def test_the_channels_keep_the_send_and_no_tool_of_the_message_store(self) -> None:
        from hooks.mcp import build_server, tool_names

        names = tool_names(build_server(["channels"]))
        assert "channel_publish" in names
        assert [name for name in names if name in ("channel_list", "channel_acknowledge", "channel_clear")] == []

    def test_a_selection_that_serves_no_tool_warns(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], serve: Callable[[], None]
    ) -> None:
        from fastmcp import FastMCP

        monkeypatch.setattr(FastMCP, "run", lambda self, **options: None)
        monkeypatch.setenv("MCP_CATEGORIES", "nonsense")
        serve()
        assert "ZERO tools" in capsys.readouterr().err

    def test_a_server_that_fails_early_gives_the_caller_its_identity_back(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from hooks.mcp import serve
        from hooks.mcp._session import resolve_session_id

        monkeypatch.setattr("hooks.mcp._current.serve_state", mock.Mock(side_effect=RuntimeError("no state")))
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "own-session")
        with pytest.raises(RuntimeError, match="no state"), caller_identity_kept():
            serve()

        assert resolve_session_id() == "own-session"

    @pytest.mark.feature("mcp-server-lean-start")
    @pytest.mark.parametrize("fault", [None, RuntimeError("no state")])
    def test_collection_is_held_while_the_server_is_built_and_runs_again_after(
        self, monkeypatch: pytest.MonkeyPatch, serve: Callable[[], None], fault: Exception | None
    ) -> None:
        import gc

        from fastmcp import FastMCP

        import hooks.mcp

        seen: list[bool] = []
        real = hooks.mcp.build_server

        def build(*args: Any) -> FastMCP[Any]:
            seen.append(gc.isenabled())
            return real(*args)

        monkeypatch.setattr(hooks.mcp, "build_server", build)
        monkeypatch.setattr("hooks.mcp._current.serve_state", mock.Mock(side_effect=fault))
        monkeypatch.setattr(FastMCP, "run", lambda *_, **__: seen.append(gc.isenabled() and gc.get_freeze_count() > 0))
        try:
            with pytest.raises(RuntimeError, match="no state") if fault else nullcontext():
                serve()
            assert seen == ([False] if fault else [False, True])
            assert gc.isenabled()
        finally:
            gc.unfreeze()


class TestServerNetworkSettings:
    """Where the server listens, per transport."""

    @pytest.mark.parametrize(
        ("transport", "path", "stateless"), [("streamable-http", "/mcp", True), ("sse", "/sse", False)]
    )
    def test_defaults(self, monkeypatch: pytest.MonkeyPatch, transport: str, path: str, stateless: bool) -> None:
        """The host is the name the installer's url uses, not merely loopback: a bind on 127.0.0.1 under a url naming
        `localhost` breaks wherever that name resolves to ::1 first."""
        from hooks.mcp import network_settings

        for var in ("MCP_HOST", "MCP_PORT", "MCP_SSE_PATH", "MCP_STREAMABLE_HTTP_PATH", "MCP_STATELESS_HTTP"):
            monkeypatch.delenv(var, raising=False)

        assert network_settings(transport) == {
            "host": "localhost",
            "port": 8642,
            "path": path,
            "stateless_http": stateless,
        }

    @pytest.mark.parametrize(("transport", "path"), [("streamable-http", "/rpc"), ("sse", "/events")])
    def test_env_overrides(self, monkeypatch: pytest.MonkeyPatch, transport: str, path: str) -> None:
        from hooks.mcp import network_settings

        monkeypatch.setenv("MCP_HOST", "0.0.0.0")
        monkeypatch.setenv("MCP_PORT", "9001")
        monkeypatch.setenv("MCP_SSE_PATH", "/events")
        monkeypatch.setenv("MCP_STREAMABLE_HTTP_PATH", "/rpc")
        monkeypatch.setenv("MCP_STATELESS_HTTP", "false")

        assert network_settings(transport) == {"host": "0.0.0.0", "port": 9001, "path": path, "stateless_http": False}

    def test_non_integer_port_warns_and_uses_default(self, monkeypatch, capsys):
        from hooks.mcp import network_settings

        monkeypatch.setenv("MCP_PORT", "not-a-port")
        assert network_settings("streamable-http")["port"] == 8642
        assert "MCP_PORT" in capsys.readouterr().err


class TestSessionScopedTools:
    """The tool that needs to know who is calling.

    Under a network transport one process serves every session, so an explicit
    argument is the only trustworthy identity — these pin that it is honoured
    and that an unresolvable caller fails loudly instead of silently writing
    state against the wrong session.
    """

    SESSION_SCOPED = ("channel_acknowledge",)

    def test_all_session_scoped_tools_accept_session_id(self, tools):
        import inspect

        for name in self.SESSION_SCOPED:
            assert "session_id" in inspect.signature(tools[name]).parameters, name

    def test_channel_acknowledge_rejects_unresolvable_caller(self, tools, monkeypatch):
        """Regression: this used to ack against the literal "unknown", so the
        broadcast kept re-injecting for every real session forever.

        Same reasoning as above — acknowledge_broadcast("") would fail anyway
        with "message not found", masking a deleted guard.
        """

        def _explode(*args, **kwargs):
            raise AssertionError("acknowledge_broadcast must not be reached without a caller")

        monkeypatch.setattr("hooks.context.broadcast.acknowledge_broadcast", _explode)
        result = json.loads(tools["channel_acknowledge"]("some-message-id"))

        assert result["success"] is False
        assert "session_id" in result["error"]

    def test_channel_acknowledge_uses_explicit_session_id(self, tools, monkeypatch):
        seen = {}

        def _fake_acknowledge(session_id, message_id):
            seen["session_id"] = session_id
            return True

        monkeypatch.setattr("hooks.context.broadcast.acknowledge_broadcast", _fake_acknowledge)
        result = json.loads(tools["channel_acknowledge"]("some-message-id", session_id="explicit-sid"))

        assert result["success"] is True
        assert seen["session_id"] == "explicit-sid"

    def test_explicit_session_id_beats_env(self, tools, monkeypatch):
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "env-sid")
        seen = {}

        def _fake_acknowledge(session_id, message_id):
            seen["session_id"] = session_id
            return True

        monkeypatch.setattr("hooks.context.broadcast.acknowledge_broadcast", _fake_acknowledge)
        tools["channel_acknowledge"]("some-message-id", session_id="explicit-sid")

        assert seen["session_id"] == "explicit-sid"

    def test_env_fallback_still_works_inside_the_callers_process(self, tools, monkeypatch):
        """Omitting the argument must keep working for a tool run in the session's own process."""
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "env-sid")
        seen = {}

        def _fake_acknowledge(session_id, message_id):
            seen["session_id"] = session_id
            return True

        monkeypatch.setattr("hooks.context.broadcast.acknowledge_broadcast", _fake_acknowledge)
        tools["channel_acknowledge"]("some-message-id")

        assert seen["session_id"] == "env-sid"
