"""The client every headless reader of an MCP server shares."""

import pytest

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]


@pytest.mark.feature("mcp-client-declines-questions")
async def test_a_question_from_an_upstream_server_is_declined_at_once() -> None:
    from fastmcp import Context, FastMCP

    from scripts import mcp_client

    server = FastMCP("asks")

    @server.tool
    async def ask(ctx: Context) -> str:
        return (await ctx.elicit("Delete the branch?", bool)).action

    async with mcp_client.connect(server, mode="legacy") as client:
        assert mcp_client.texts(await client.call_tool_mcp("ask", {})) == ["decline"]
