from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from functools import partial
from importlib.metadata import version
from pathlib import Path
from typing import TYPE_CHECKING, Unpack
from unittest.mock import AsyncMock, MagicMock

import anyio
import pytest

if TYPE_CHECKING:
    from fastmcp.client.transports import ClientTransport

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]


def memory_transport(run: Callable[..., Awaitable[None]]) -> ClientTransport:
    from fastmcp.client.transports import ClientTransport
    from fastmcp.client.transports.base import SessionKwargs, TransportOptions
    from mcp import ClientSession
    from mcp.shared.memory import create_client_server_memory_streams

    class MemoryTransport(ClientTransport):
        def __init__(self, run: Callable[..., Awaitable[None]]) -> None:
            self.run = run

        @asynccontextmanager
        async def connect_session(
            self,
            *,
            transport_options: TransportOptions | None = None,
            **session_kwargs: Unpack[SessionKwargs],
        ) -> AsyncIterator[ClientSession]:
            options = transport_options or TransportOptions()
            failure: BaseException | None = None
            async with create_client_server_memory_streams() as (client_streams, server_streams):

                async def serve() -> None:
                    await self.run(*server_streams)

                async with anyio.create_task_group() as group:
                    group.start_soon(serve)
                    try:
                        async with options.session_class(
                            read_stream=client_streams[0], write_stream=client_streams[1], **session_kwargs
                        ) as session:
                            yield session
                    except BaseException as exc:
                        failure = exc
                    finally:
                        group.cancel_scope.cancel()
            if failure is not None:
                raise failure

    return MemoryTransport(run)


@pytest.fixture(autouse=True)
def installed_sdk_two() -> None:
    assert version("mcp").split(".")[0] == "2"


@pytest.mark.feature("mcp-lowlevel-sdk-round-trips")
@pytest.mark.asyncio
async def test_inbox_channel_round_trip(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastmcp import Client
    from mcp import types

    from scripts.inbox import channel

    answer = MagicMock(return_value="reply accepted")
    monkeypatch.setattr(channel, "answer", answer)
    store = MagicMock()
    transport = memory_transport(partial(channel.run, store, "compat-session", active=False))
    async with Client(transport, mode="legacy", timeout=5) as client:
        initialized = client.initialize_result
        assert initialized is not None
        assert initialized.server_info.name == channel.NAME
        assert initialized.capabilities.experimental == {"claude/channel": {}}
        listed = await client.list_tools_mcp()
        assert [tool.name for tool in listed.tools] == ["reply"]
        result = await client.call_tool_mcp("reply", {"item_id": "compat-item", "text": "hello"})
        assert not result.is_error
        assert result.content == [types.TextContent(type="text", text="reply accepted")]
    answer.assert_called_once_with(store, "compat-session", "compat-item", "hello", "")


@pytest.mark.feature("mcp-lowlevel-sdk-round-trips")
@pytest.mark.asyncio
async def test_serena_router_round_trip(tmp_path: Path) -> None:
    from fastmcp import Client
    from mcp import types
    from mcp.server.runner import serve_loop

    from hooks.serena_router import server as router
    from hooks.serena_router.binding import WORKTREE, Binding
    from hooks.serena_router.pool import Pool

    expected = types.CallToolResult(content=[types.TextContent(type="text", text="symbols returned")])
    backend = MagicMock()
    backend.call = AsyncMock(return_value=expected)
    pool = MagicMock(spec=Pool)
    pool.binding.return_value = Binding(root=tmp_path, kind=WORKTREE)
    pool.get = AsyncMock(return_value=backend)
    tool = types.Tool(
        name="get_symbols_overview",
        input_schema={"type": "object", "properties": {"relative_path": {"type": "string"}}},
        annotations=types.ToolAnnotations(read_only_hint=True),
    )
    server = router.build_server(pool, [tool])
    transport = memory_transport(partial(serve_loop, server, lifespan_state={}))
    async with Client(transport, mode="legacy", timeout=5) as client:
        initialized = client.initialize_result
        assert initialized is not None
        assert initialized.server_info.name == "serena"
        listed = await client.list_tools_mcp()
        assert [item.name for item in listed.tools] == [tool.name]
        result = await client.call_tool_mcp(tool.name, {"relative_path": "example.py"})
        assert not result.is_error
        assert result.content == expected.content
    pool.get.assert_awaited_once_with(tmp_path)
    backend.call.assert_awaited_once_with(tool.name, {"relative_path": "example.py"})


@pytest.mark.feature("mcp-lowlevel-sdk-round-trips")
@pytest.mark.asyncio
async def test_browser_proxy_round_trip(tmp_path: Path) -> None:
    from fastmcp import Client
    from mcp import types
    from mcp.server.runner import serve_loop

    from scripts.profiles import browser

    tool = types.Tool(
        name="browser_take_screenshot",
        input_schema={"type": "object", "properties": {"filename": {"type": "string"}}},
    )
    expected = types.CallToolResult(content=[types.TextContent(type="text", text="screenshot saved")])
    upstream = MagicMock(spec=browser.Upstream)
    upstream.list_tools = AsyncMock(return_value=types.ListToolsResult(tools=[tool]))
    upstream.call_tool = AsyncMock(return_value=expected)
    server = browser.proxy(upstream, tmp_path)
    transport = memory_transport(partial(serve_loop, server, lifespan_state={}))
    async with Client(transport, mode="legacy", timeout=5) as client:
        initialized = client.initialize_result
        assert initialized is not None
        assert initialized.server_info.name == "swarm-browser"
        listed = await client.list_tools_mcp()
        assert [item.name for item in listed.tools] == [tool.name]
        result = await client.call_tool_mcp(tool.name, {"filename": "nested/compat.png"})
        assert not result.is_error
        assert result.content == expected.content
    upstream.list_tools.assert_awaited_once_with()
    upstream.call_tool.assert_awaited_once_with(tool.name, {"filename": str(tmp_path / "compat.png")})
