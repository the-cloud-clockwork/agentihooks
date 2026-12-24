"""Doubles for tests of the shared MCP server and of the clients that read other servers."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import pytest

if TYPE_CHECKING:
    from fastmcp import FastMCP
    from fastmcp.client.transports import StreamableHttpTransport
    from mcp.types import CallToolResult


def served(server: FastMCP[Any]) -> dict[str, Callable[..., str]]:
    """The function behind each tool the server lists."""
    from fastmcp.tools import FunctionTool

    return {tool.name: tool.fn for tool in asyncio.run(server.list_tools()) if isinstance(tool, FunctionTool)}


class Gateway:
    """A gateway that answers one tool call, in the place of the client that connects to it."""

    def __init__(self, texts: list[str], error: bool, connect_delay: float, call_delay: float) -> None:
        self.texts, self.error = texts, error
        self.connect_delay, self.call_delay = connect_delay, call_delay
        self.calls: list[tuple[Any, ...]] = []

    def connect(self, transport: StreamableHttpTransport) -> Gateway:
        from scripts import mcp_client

        assert transport.httpx_client_factory is mcp_client.gateway_client
        self.calls.append(("connect", transport.url, transport.headers))
        return self

    async def __aenter__(self) -> Gateway:
        await asyncio.sleep(self.connect_delay)
        self.calls.append(("connected",))
        return self

    async def __aexit__(self, *exc: object) -> None:
        self.calls.append(("closed",))

    async def call_tool_mcp(self, name: str, arguments: dict[str, Any]) -> CallToolResult:
        from mcp.types import CallToolResult, ImageContent, TextContent

        self.calls.append(("call", name, arguments))
        await asyncio.sleep(self.call_delay)
        image = ImageContent(type="image", data="", mime_type="image/png")
        return CallToolResult(
            content=[image, *(TextContent(type="text", text=text) for text in self.texts)], is_error=self.error
        )


def gateway(
    monkeypatch: pytest.MonkeyPatch,
    texts: list[str],
    *,
    error: bool = False,
    connect_delay: float = 0.0,
    call_delay: float = 0.0,
) -> list[tuple[Any, ...]]:
    """Put a gateway behind the shared client; the list it returns fills with what reached it."""
    from scripts import mcp_client

    double = Gateway(texts, error, connect_delay, call_delay)
    monkeypatch.setattr(mcp_client, "connect", double.connect)
    return double.calls


def gateway_headers(server: str, key: str = "fixture") -> dict[str, str]:
    return {"Authorization": f"Bearer {key}", "Host": "llm.homeofanton.com", "x-mcp-servers": server}
