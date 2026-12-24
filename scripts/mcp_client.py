"""The FastMCP client every headless reader of an MCP server uses.

No operator sits behind these readers, so a server's question is declined at once. They open with the handshake every
upstream speaks instead of probing for the newer protocol revision first.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import httpx2
    from fastmcp import Client
    from mcp.types import CallToolResult

GATEWAY_HOST = "llm.homeofanton.com"


async def _decline(message: str, response_type: object, params: object, context: object) -> Any:
    from fastmcp.client.elicitation import ElicitResult

    return ElicitResult(action="decline")


def connect(
    transport: Any,
    *,
    roots: list[str] | None = None,
    timeout: float | None = None,
    init_timeout: float | None = None,
    mode: str = "legacy",
) -> Client[Any]:
    from fastmcp import Client

    return Client(
        transport, elicitation_handler=_decline, roots=roots, timeout=timeout, init_timeout=init_timeout, mode=mode
    )


async def _name_tls(request: httpx2.Request) -> None:
    request.extensions["sni_hostname"] = request.headers["Host"]


def gateway_client(
    headers: dict[str, str] | None = None,
    timeout: httpx2.Timeout | None = None,
    auth: httpx2.Auth | None = None,
    follow_redirects: bool = True,
) -> httpx2.AsyncClient:
    """An HTTP client that reaches the gateway by address and names its host to TLS."""
    import httpx2

    return httpx2.AsyncClient(
        headers=headers,
        timeout=timeout or httpx2.Timeout(30.0, read=None),
        auth=auth,
        follow_redirects=follow_redirects,
        event_hooks={"request": [_name_tls]},
    )


async def gateway_call(
    url: str, key: str, server: str, tool: str, arguments: dict[str, Any], timeout: float
) -> CallToolResult:
    """One tool call through the gateway, the connection included, within timeout seconds."""
    from fastmcp.client.transports import StreamableHttpTransport

    headers = {"Authorization": f"Bearer {key}", "Host": GATEWAY_HOST, "x-mcp-servers": server}
    transport = StreamableHttpTransport(url, headers=headers, httpx_client_factory=gateway_client)
    async with asyncio.timeout(timeout):
        async with connect(transport) as client:
            return await client.call_tool_mcp(tool, arguments)


def texts(result: CallToolResult) -> list[str]:
    return [item.text for item in result.content if item.type == "text"]
