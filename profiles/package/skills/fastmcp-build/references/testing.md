# Clients and tests

Contents: in memory, over HTTP without a port, connecting to a real server, what to assert.

## In memory

```python
from typing import Annotated

import pytest
from fastmcp import Client, FastMCP
from fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

mcp = FastMCP("orders", mask_error_details=True)


@mcp.tool(annotations=ToolAnnotations(read_only_hint=True))
def state(number: Annotated[int, Field(description="Order number")]) -> str:
    """Return the state of one order."""
    if number != 1:
        raise ToolError(f"no order {number}")
    return "open"


async def test_state_answers_and_refuses() -> None:
    async with Client(mcp) as client:
        assert [tool.name for tool in await client.list_tools()] == ["state"]
        assert (await client.call_tool("state", {"number": 1})).data == "open"
        with pytest.raises(ToolError, match="no order 2"):
            await client.call_tool("state", {"number": 2})
```

- `data` is the typed value, `structured_content` the raw object, `content` the text blocks.
- `client.call_tool_mcp` returns the protocol result and never raises for a tool error: read `is_error`.
- `client.read_resource` returns a list of contents, `client.get_prompt` the rendered messages.
- `mcp.list_tools()` on the server is a coroutine that needs no client.

## Over HTTP without a port

```python
import asyncio

from fastmcp import FastMCP
from fastmcp.server.dependencies import get_http_headers
from fastmcp.utilities.tests import asgi_client
from mcp.types import ToolAnnotations

mcp = FastMCP("who")


@mcp.tool(annotations=ToolAnnotations(read_only_hint=True))
def caller() -> str:
    """Return the caller the request names."""
    return get_http_headers().get("x-notes-caller", "")


async def ask(name: str) -> str:
    async with asgi_client(mcp, headers={"x-notes-caller": name}) as client:
        return (await client.call_tool("caller")).data


async def test_two_callers_get_their_own_answer() -> None:
    assert await asyncio.gather(ask("first"), ask("second")) == ["first", "second"]
```

The whole HTTP stack runs, headers and Host check included. `fastmcp.utilities.tests.asgi_server` serves several
clients from one fixture.

## Connecting to a real server

```python
from fastmcp import Client
from fastmcp.client.elicitation import ElicitResult
from fastmcp.client.transports import StreamableHttpTransport


async def decline(message: str, response_type: object, params: object, context: object) -> ElicitResult:
    return ElicitResult(action="decline")


async def read_state(url: str, token: str) -> str:
    transport = StreamableHttpTransport(url, headers={"Authorization": f"Bearer {token}"})
    async with Client(transport, elicitation_handler=decline, timeout=30, init_timeout=10) as client:
        return (await client.call_tool("state", {"number": 1})).data
```

- A program with no user at it declines every question, as above.
- The default `mode="auto"` probes for the newest protocol revision first. A gateway that answers the probe badly
  needs `mode="legacy"`.
- An own HTTP client goes in as `httpx_client_factory` and is an `httpx2.AsyncClient`, never an `httpx` one.
- `fastmcp.client.transports.StdioTransport` starts a server that only speaks over its own standard streams.

## What to assert

- Names, required arguments and types of every tool against a stored inventory.
- One result and one refusal per tool; the refusal names the next step.
- A result over the limit comes back cut, with the note at its end.
- Two callers at the same time, each with its own answer.
- One call to the real process, started as its supervisor starts it.
