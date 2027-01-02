"""Bounds on the four FastMCP tools that serve resources and prompts to a session without either.

`ResourcesAsTools` and `PromptsAsTools` make the tools and decide what they answer. This transform gives a list in
pages and a text in pieces, leaves out the arguments only a prompt menu fills and names what was not found.
"""

from __future__ import annotations

import asyncio
import inspect
import json
from collections.abc import Awaitable, Callable, Sequence
from typing import TYPE_CHECKING, Annotated, Any

from fastmcp.exceptions import DisabledError, NotFoundError, ToolError
from fastmcp.server.transforms import Transform
from fastmcp.tools import Tool, ToolResult
from fastmcp.tools.base import InputRequiredToolResult
from fastmcp.tools.tool_transform import forward
from mcp.types import TextContent, ToolAnnotations
from pydantic import Field

from hooks.mcp._library import LIBRARY, UNREADABLE, caller_root
from hooks.mcp.doctrine import ALWAYS_LOAD
from hooks.mcp.prompts import WORDS

if TYPE_CHECKING:
    from fastmcp.server.transforms import GetToolNext
    from fastmcp.utilities.versions import VersionSpec

ROWS = 50
PIECE = 40_000
LOADED = frozenset({"list_resources", "read_resource"})


async def _bounded(bound: Callable[[str], list[str]], **arguments: Any) -> ToolResult:
    """The answer of the FastMCP tool as the texts the bound makes of it."""
    try:
        result = await forward(**arguments)
    except (NotFoundError, DisabledError) as exc:
        raise ToolError(str(exc)) from exc
    if isinstance(result, InputRequiredToolResult):
        return result
    text = "".join(block.text for block in result.content if isinstance(block, TextContent))
    return ToolResult(content=[TextContent(type="text", text=part) for part in bound(text)])


async def _home_notice() -> list[str]:
    """What a reader is told once its home changed on disk under this server, for a client that hears no
    notification: a part of the answer of its own, so the text read stays what the home holds."""
    try:
        root = caller_root()
        sentence = (await asyncio.to_thread(LIBRARY.notice, root)).get("notice", "") if root else ""
    except UNREADABLE:
        return []
    return [f"[{sentence}]"] if sentence else []


async def list_resources(
    prefix: Annotated[str, Field(description="Only addresses that start with this, such as skill://handoff/")] = "",
    page: Annotated[int, Field(description="Which page of fifty to return, the first being 1")] = 1,
) -> ToolResult:
    """List the resources and resource templates this server serves you, fifty to a page.

    Returns a JSON array. A resource has a 'uri', a template a 'uri_template' with placeholders like {name}.
    """

    def bound(text: str) -> list[str]:
        rows = [row for row in json.loads(text) if (row.get("uri") or row["uri_template"]).startswith(prefix)]
        pages = max((len(rows) + ROWS - 1) // ROWS, 1)
        asked = max(page, 1)
        shown = json.dumps(rows[(asked - 1) * ROWS : asked * ROWS], ensure_ascii=False)
        return [shown] if pages == asked == 1 else [shown, f"[page {asked} of {pages}, {len(rows)} in all]"]

    return await _bounded(bound)


async def read_resource(
    uri: str,
    offset: Annotated[int, Field(description="The first character to return; a long text names the next one")] = 0,
) -> ToolResult:
    """Read a resource by its address; for a template fill in its placeholders.

    Returns the text, at most 40,000 characters at a time. Binary content is base64-encoded.
    """

    def bound(text: str) -> list[str]:
        start = max(offset, 0)
        end = start + PIECE
        cut = [f"[cut at character {end} of {len(text)}: read on with offset={end}]"] if end < len(text) else []
        return [text[start:end], *cut]

    result = await _bounded(bound, uri=uri)
    if isinstance(result, InputRequiredToolResult):
        return result
    told = [TextContent(type="text", text=part) for part in await _home_notice()]
    return ToolResult(content=[*result.content, *told])


async def list_prompts() -> ToolResult:
    """List the prompts this server serves you, as JSON with the name, description and arguments of each."""

    def bound(text: str) -> list[str]:
        rows = json.loads(text)
        for row in rows:
            row["arguments"] = [argument for argument in row["arguments"] if argument["name"] not in WORDS]
        return [json.dumps(rows, ensure_ascii=False)]

    return await _bounded(bound)


async def get_prompt(name: str, arguments: dict[str, Any] | None = None) -> ToolResult:
    """Get a prompt filled in, as JSON with a messages array. Give its arguments by name."""
    return await _bounded(lambda text: [text], name=name, arguments=arguments)


BOUNDED: dict[str, Callable[..., Awaitable[ToolResult]]] = {
    "list_resources": list_resources,
    "read_resource": read_resource,
    "list_prompts": list_prompts,
    "get_prompt": get_prompt,
}


def _with_bounds(tool: Tool) -> Tool:
    bounded = BOUNDED.get(tool.name)
    if bounded is None:
        return tool
    return Tool.from_tool(
        tool,
        transform_fn=bounded,
        description=inspect.getdoc(bounded),
        annotations=ToolAnnotations(read_only_hint=True),
        output_schema=None,
        meta={**(tool.meta or {}), **(ALWAYS_LOAD if tool.name in LOADED else {})},
    )


class BoundedBridge(Transform):
    """Puts the bounds on the tools of the two FastMCP transforms added before it."""

    async def list_tools(self, tools: Sequence[Tool]) -> Sequence[Tool]:
        return [_with_bounds(tool) for tool in tools]

    async def get_tool(self, name: str, call_next: GetToolNext, *, version: VersionSpec | None = None) -> Tool | None:
        found = await super().get_tool(name, call_next, version=version)
        return _with_bounds(found) if found is not None else None
