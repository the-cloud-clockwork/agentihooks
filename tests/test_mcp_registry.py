"""Tests for hooks.mcp module."""

from collections.abc import Callable
from contextlib import nullcontext
from pathlib import Path
from typing import Any
from unittest import mock

import pytest

from tests.mcp_doubles import caller_identity_kept
from tests.mcp_doubles import serve as serve

# build_server loads the MCP SDK: every file that loads it shares one worker.
pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]

_SESSION_ENV_VARS = ("CLAUDE_CODE_SESSION_ID", "CLAUDE_SESSION_ID")


@pytest.fixture
def tools(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    import asyncio

    from fastmcp import Client

    from hooks.mcp import build_server

    for var in _SESSION_ENV_VARS:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("MCP_CATEGORIES", "all")

    async def listed() -> dict[str, Any]:
        async with Client(build_server()) as client:
            return {tool.name: tool for tool in await client.list_tools()}

    return asyncio.run(listed())


class TestMCPRegistry:
    """Test MCP tool registry and server building."""

    def test_category_modules_defined(self):
        """CATEGORY_MODULES maps categories to module paths."""
        from hooks.mcp.tools import CATEGORY_MODULES

        assert isinstance(CATEGORY_MODULES, dict)
        assert len(CATEGORY_MODULES) > 0

    def test_known_categories(self) -> None:
        """Only the agentihooks-native categories are registered."""
        from hooks.mcp.tools import CATEGORY_MODULES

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

    @pytest.mark.feature("sdk-two-httpx2-migration")
    def test_build_server_callable(self) -> None:
        from fastmcp import FastMCP

        from hooks.mcp import build_server

        assert isinstance(build_server(), FastMCP)


class TestTransportResolution:
    @pytest.mark.parametrize("value", [None, "", "http", " HTTP "])
    @pytest.mark.feature("mcp-composition-root")
    def test_http_is_the_only_transport(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], value: str | None
    ) -> None:
        from hooks.mcp import resolve_transport

        if value is None:
            monkeypatch.delenv("MCP_TRANSPORT", raising=False)
        else:
            monkeypatch.setenv("MCP_TRANSPORT", value)
        assert resolve_transport() == "http"
        assert capsys.readouterr().err == ""

    @pytest.mark.parametrize("value", ["http", "sse", "streamable-http", "streamable_http", "SSE", " sse "])
    @pytest.mark.feature("mcp-composition-root")
    def test_accepts_valid_transports(self, monkeypatch: pytest.MonkeyPatch, value: str) -> None:
        from hooks.mcp import resolve_transport

        monkeypatch.setenv("MCP_TRANSPORT", value)
        assert resolve_transport() == "http"

    @pytest.mark.parametrize("value", [" STREAMABLE-HTTP ", "streamable_http", "sse", "SSE", " sse "])
    @pytest.mark.feature("mcp-composition-root")
    def test_streamable_http_is_a_warned_alias(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], value: str
    ) -> None:
        from hooks.mcp import resolve_transport

        monkeypatch.setenv("MCP_TRANSPORT", value)
        assert resolve_transport() == "http"
        assert "MCP_TRANSPORT=http" in capsys.readouterr().err

    @pytest.mark.parametrize("value", ["stdio", "STDIO", "websocket"])
    @pytest.mark.feature("mcp-composition-root")
    def test_other_transports_are_refused(self, monkeypatch: pytest.MonkeyPatch, value: str) -> None:
        from hooks.mcp import resolve_transport

        monkeypatch.setenv("MCP_TRANSPORT", value)
        with pytest.raises(SystemExit, match="MCP_TRANSPORT=http") as refused:
            resolve_transport()
        assert value.strip().lower() in str(refused.value)


class TestToolFilters:
    def test_allowed_tools_keeps_the_named_tools_of_the_chosen_categories(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from hooks.mcp import build_server, tool_names

        monkeypatch.setenv("ALLOWED_TOOLS", "Channel_Publish, timer_add")
        assert tool_names(build_server(["channels", "culture"])) == ["channel_publish"]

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
        monkeypatch.setenv("ALLOWED_TOOLS", "absent")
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
    @pytest.mark.parametrize("transport", ["http", "sse", "streamable-http", "streamable_http"])
    @pytest.mark.feature("mcp-composition-root")
    def test_defaults(self, monkeypatch: pytest.MonkeyPatch, transport: str) -> None:
        from hooks.mcp import http_binding

        monkeypatch.setenv("MCP_TRANSPORT", transport)
        for var in ("MCP_HOST", "MCP_PORT", "MCP_STREAMABLE_HTTP_PATH", "MCP_STATELESS_HTTP"):
            monkeypatch.delenv(var, raising=False)
        assert http_binding() == {
            "host": "localhost",
            "port": 8642,
            "path": "/mcp",
            "stateless_http": True,
        }

    @pytest.mark.parametrize("transport", ["http", "sse", "streamable-http", "streamable_http"])
    @pytest.mark.feature("mcp-composition-root")
    def test_env_overrides(self, monkeypatch: pytest.MonkeyPatch, transport: str) -> None:
        from hooks.mcp import http_binding

        monkeypatch.setenv("MCP_TRANSPORT", transport)
        monkeypatch.setenv("MCP_SSE_PATH", "/events")
        monkeypatch.setenv("MCP_HOST", "0.0.0.0")
        monkeypatch.setenv("MCP_PORT", "9001")
        monkeypatch.setenv("MCP_STREAMABLE_HTTP_PATH", "/rpc")
        monkeypatch.setenv("MCP_STATELESS_HTTP", "false")
        assert http_binding() == {"host": "0.0.0.0", "port": 9001, "path": "/rpc", "stateless_http": False}

    @pytest.mark.feature("mcp-composition-root")
    def test_non_integer_port_warns_and_uses_default(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from hooks.mcp import http_binding

        monkeypatch.setenv("MCP_PORT", "not-a-port")
        assert http_binding()["port"] == 8642
        assert "MCP_PORT" in capsys.readouterr().err


@pytest.mark.feature("mcp-composition-root")
def test_legacy_tools_are_module_level_coroutines() -> None:
    import importlib
    import inspect

    from hooks.mcp.tools import CATEGORY_MODULES

    for category in ("channels", "conditions", "enforcement", "scheduler"):
        module = importlib.import_module(CATEGORY_MODULES[category])
        assert isinstance(module.TOOLS, tuple)
        for function in module.TOOLS:
            assert inspect.iscoroutinefunction(function), function.__name__
            assert function.__qualname__ == function.__name__


@pytest.mark.feature("mcp-composition-root")
def test_legacy_names_and_read_only_hints(tools: dict[str, Any]) -> None:
    retained = {
        "channel_publish",
        "brain_refresh",
        "brain_status",
        "condition_set",
        "condition_list",
        "condition_show",
        "condition_clear",
        "enforcement_set",
        "enforcement_list",
        "enforcement_clear",
        "timer_add",
        "timer_list",
        "timer_cancel",
        "stopwatch_start",
        "stopwatch_stop",
        "stopwatch_show",
        "cron_add",
        "cron_list",
        "cron_remove",
    }
    assert len(retained) == 19
    assert retained <= tools.keys()
    assert not {"channel_list", "channel_acknowledge", "channel_clear"} & tools.keys()
    for name in retained:
        if name.endswith(("_list", "_show", "_status")):
            assert tools[name].annotations is not None, name
            assert tools[name].annotations.read_only_hint is True, name


@pytest.mark.feature("mcp-composition-root")
def test_composition_root_reports_installed_version() -> None:
    from importlib.metadata import version

    from hooks.mcp import build_server

    assert build_server(["channels"]).version == version("agentihooks")


@pytest.fixture
def without_package_metadata(monkeypatch: pytest.MonkeyPatch) -> None:
    from importlib import metadata

    distribution = metadata.distribution

    def missing(name: str) -> metadata.Distribution:
        if name == "agentihooks":
            raise metadata.PackageNotFoundError(name)
        return distribution(name)

    monkeypatch.setattr(metadata, "distribution", missing)


@pytest.mark.feature("mcp-composition-root")
def test_composition_root_reports_unknown_without_package_metadata(
    without_package_metadata: None,
) -> None:
    from hooks.mcp import build_server

    assert build_server(["channels"]).version == "unknown"


@pytest.mark.feature("mcp-doctrine-contract")
def test_doctrine_read_reports_unknown_without_package_metadata(
    tmp_path: Path,
    without_package_metadata: None,
) -> None:
    import json

    from hooks.mcp.doctrine import doctrine_read
    from tests.mcp_homes import write_home

    root = write_home(tmp_path / "profile", {"rule/one": "# One rule\nRULE\n"})

    result = json.loads(doctrine_read("rule/one", home=str(root)))

    assert result["success"] is True
    assert result["text"] == "# One rule\nRULE\n"
    assert result["_meta"]["doctrine/version"] == "unknown"


@pytest.mark.feature("mcp-composition-root")
def test_allowlist_uses_only_and_keeps_non_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio

    from fastmcp import Client, FastMCP

    from hooks.mcp import build_server

    enabled: list[dict[str, Any]] = []
    original = FastMCP.enable

    def enable(self: FastMCP[Any], **options: Any) -> Any:
        enabled.append(options)
        return original(self, **options)

    monkeypatch.setattr(FastMCP, "enable", enable)
    monkeypatch.setenv("ALLOWED_TOOLS", "channel_publish")
    server = build_server(["channels"])

    @server.resource("test://one")
    async def one() -> str:
        return "one"

    @server.resource("test://many/{name}")
    async def many(name: str) -> str:
        return name

    @server.prompt
    async def hello() -> str:
        return "hello"

    async def listed() -> None:
        async with Client(server) as client:
            assert [tool.name for tool in await client.list_tools()] == ["channel_publish"]
            assert [str(resource.uri) for resource in await client.list_resources()] == ["test://one"]
            assert len(await client.list_resource_templates()) == 1
            assert [prompt.name for prompt in await client.list_prompts()] == ["hello"]

    asyncio.run(listed())
    assert any(options.get("only") is True and options.get("names") == {"channel_publish"} for options in enabled)


@pytest.mark.feature("mcp-composition-root")
def test_retained_legacy_tools_keep_json_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio
    import json
    from unittest.mock import Mock

    from fastmcp import Client
    from mcp.types import TextContent

    from hooks.mcp import build_server

    failure = Mock(side_effect=RuntimeError("legacy failure"))
    for name in (
        "scripts.inbox.channel_send.publish",
        "hooks.context.conditions.require_master",
        "hooks.context.conditions.inventory",
        "hooks.context.enforcement.add_enforcement",
        "hooks.context.enforcement.list_enforcements",
        "hooks.context.enforcement.clear_enforcement",
        "scripts.scheduler.commands.connect",
    ):
        monkeypatch.setattr(name, failure)
    server = build_server(["channels", "connectors", "conditions", "enforcement", "scheduler"])
    for name in ("connector_refresh", "connector_status"):
        monkeypatch.setattr(
            f"hooks.mcp.connectors.{name}",
            Mock(return_value=json.dumps({"success": False, "error": "legacy failure"})),
        )
    calls = {
        "channel_publish": {"channel": "probe", "message": "probe"},
        "brain_refresh": {},
        "brain_status": {},
        "condition_set": {"step": "pre", "matcher": "any", "name": "probe", "script": "true"},
        "condition_list": {},
        "condition_show": {"file": "probe.sh"},
        "condition_clear": {"file": "probe.sh"},
        "enforcement_set": {"message": "probe"},
        "enforcement_list": {},
        "enforcement_clear": {"tag": "probe"},
        "timer_add": {"message": "probe", "delay": "1s"},
        "timer_list": {},
        "timer_cancel": {"timer_id": "probe"},
        "stopwatch_start": {"message": "probe", "limit": "1s"},
        "stopwatch_stop": {"stopwatch_id": "probe"},
        "stopwatch_show": {"stopwatch_id": "probe"},
        "cron_add": {"message": "probe", "expression": "0 * * * *"},
        "cron_list": {},
        "cron_remove": {"cron_id": "probe"},
    }

    async def answered() -> None:
        async with Client(server) as client:
            advertised = {tool.name: tool for tool in await client.list_tools()}
            for name, arguments in calls.items():
                assert advertised[name].output_schema is None, name
                reply = await client.call_tool_mcp(name, arguments)
                assert not reply.is_error, name
                assert len(reply.content) == 1, name
                assert isinstance(reply.content[0], TextContent), name
                assert json.loads(reply.content[0].text) == {"success": False, "error": "legacy failure"}, name

    asyncio.run(answered())


@pytest.mark.feature("mcp-composition-root")
@pytest.mark.parametrize("stored", ["sse", "streamable-http", "streamable_http"])
def test_installer_and_daemon_migrate_legacy_settings(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], stored: str
) -> None:
    from scripts import install, mcp_daemon

    monkeypatch.setenv("AGENTIHOOKS_MCP_TRANSPORT", stored)
    monkeypatch.setenv("MCP_TRANSPORT", stored)
    assert install._validate_mcp_transport_or_exit() == "http"
    assert mcp_daemon.configured_transport() == "http"
    assert install._build_mcp_config()["mcpServers"]["agentihooks"]["type"] == "http"
    assert "MCP_TRANSPORT=http" in capsys.readouterr().err


@pytest.mark.feature("mcp-composition-root")
def test_installer_and_daemon_refuse_stdio_settings(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts import install, mcp_daemon

    monkeypatch.setenv("AGENTIHOOKS_MCP_TRANSPORT", "stdio")
    monkeypatch.setenv("MCP_TRANSPORT", "stdio")
    launch = mock.Mock()
    monkeypatch.setattr(mcp_daemon, "ensure_running", launch)
    with pytest.raises(SystemExit):
        install._validate_mcp_transport_or_exit()
    assert mcp_daemon.configured_transport() == "stdio"
    assert not mcp_daemon.ensure()
    launch.assert_not_called()
    output = capsys.readouterr().err
    assert "stdio" in output and "http" in output
