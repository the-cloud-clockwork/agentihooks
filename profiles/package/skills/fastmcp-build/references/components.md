# Components and composition

Contents: tools, results, resources, prompts, composing servers, middleware, lifespan.

## Tools

```python
from typing import Annotated

from fastmcp import Context, FastMCP
from fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

mcp = FastMCP("orders", instructions="Look up orders by number.", mask_error_details=True, list_page_size=50)


@mcp.tool(annotations=ToolAnnotations(read_only_hint=True), timeout=30)
async def find_order(number: Annotated[int, Field(description="Order number", ge=1)], ctx: Context) -> dict[str, str]:
    """Return one order by its number."""
    await ctx.report_progress(progress=0, total=1)
    if number > 1000:
        raise ToolError(f"no order {number}; list_orders shows the known numbers")
    return {"number": str(number), "state": "open"}
```

- The docstring's first sentence is the description the model picks by.
- A parameter typed `Context` is injected and never shown to the client.
- A plain function runs in a worker thread, so blocking work is safe in one. In an `async` one it stalls every caller.
- `mask_error_details=True` hides the text of every exception but `ToolError`, `ResourceError` and `PromptError`.

## Results

- The return annotation becomes the output schema and the value arrives as structured content beside its text.
- A harness that refuses output schemas gets plain text from `@mcp.tool(output_schema=None)`.
- Return `fastmcp.tools.ToolResult` to set text, structured content and metadata apart.
- Result fields are snake case in Python: `is_error`, `structured_content`, `input_schema`, `mime_type`, `uri_template`.

## Resources

```python
from fastmcp import FastMCP
from fastmcp.exceptions import ResourceError
from fastmcp.resources import ResourceContent, ResourceResult

mcp = FastMCP("notes")
NOTES = {"first": "# First"}


@mcp.resource("note://{name}", mime_type="text/markdown")
def note(name: str) -> ResourceResult:
    """One note by name."""
    if name not in NOTES:
        raise ResourceError(f"no note {name}")
    return ResourceResult([ResourceContent(NOTES[name], mime_type="text/markdown")])
```

- Braces in the address make a template. `{path*}` takes slashes, `{?page}` a query parameter with a default.
- Values with `..`, an absolute path or a null byte are refused before the function runs. Keep `resource_security` on.
- A harness that cannot browse resources reads them through `fastmcp.server.transforms.ResourcesAsTools`, and prompts
  through `fastmcp.server.transforms.PromptsAsTools`. Each takes the server: `mcp.add_transform(ResourcesAsTools(mcp))`.

## Prompts

```python
from fastmcp import FastMCP
from fastmcp.prompts import Message

mcp = FastMCP("notes")


@mcp.prompt
def review(name: str) -> list[Message]:
    """Ask for a review of one note."""
    return [Message(f"Review the note {name}.")]
```

## Composing servers

- Same process, own tools: a function per category that takes the server and registers on it.
- Another `FastMCP` object: `mcp.mount(other, namespace="billing")`. Its tools arrive as `billing_NAME`.
- A server elsewhere: `fastmcp.server.create_proxy` takes its URL and returns a server to mount.
- Show less: `mcp.disable(names={"old_tool"})`, or `mcp.enable(tags={"public"}, only=True)`. It covers list and call.
- Change what is listed without touching the tool: subclass `fastmcp.server.transforms.Transform` and override both
  the list method and the get method, or a hidden tool still answers.

## Middleware

```python
from fastmcp import FastMCP
from fastmcp.server.middleware.rate_limiting import RateLimitingMiddleware
from fastmcp.server.middleware.response_limiting import ResponseLimitingMiddleware

mcp = FastMCP("notes")
mcp.add_middleware(RateLimitingMiddleware(max_requests_per_second=20, burst_capacity=40))
mcp.add_middleware(ResponseLimitingMiddleware(max_size=80_000))
```

- `max_size` counts bytes. A result over it is cut to one text block with a note at its end.
- A tool under the limiter is listed without its output schema, because a cut result could not match it.
- Every caller shares one rate limit until `get_client_id` returns a key per caller.
- Own middleware: subclass `fastmcp.server.middleware.Middleware`, override `on_call_tool` or a sibling, await
  `call_next(context)`.

## Lifespan

```python
from collections.abc import AsyncIterator
from typing import Annotated, Any

from fastmcp import Context, FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.lifespan import lifespan
from mcp.types import ToolAnnotations
from pydantic import Field


@lifespan
async def store(server: FastMCP) -> AsyncIterator[dict[str, Any]]:
    yield {"orders": {1: "open"}}


mcp = FastMCP("orders", lifespan=store)


@mcp.tool(annotations=ToolAnnotations(read_only_hint=True))
async def state(number: Annotated[int, Field(description="Order number")], ctx: Context) -> str:
    """Return the state of one order."""
    found = ctx.lifespan_context["orders"].get(number)
    if found is None:
        raise ToolError(f"no order {number}")
    return found
```

It opens once when the server starts, not once per caller, so keep only what every caller shares in it. Two of them
join with `|`.
