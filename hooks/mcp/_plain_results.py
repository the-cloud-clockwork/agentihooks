"""Every agentihooks tool answers one JSON text, so none declares an output schema: older Claude Code refuses one."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from fastmcp.server.transforms import GetToolNext, Transform

if TYPE_CHECKING:
    from fastmcp.tools import Tool
    from fastmcp.utilities.versions import VersionSpec


def _plain(tool: Tool) -> Tool:
    return tool.model_copy(update={"output_schema": None})


class PlainResults(Transform):
    async def list_tools(self, tools: Sequence[Tool]) -> Sequence[Tool]:
        return [_plain(tool) for tool in tools]

    async def get_tool(self, name: str, call_next: GetToolNext, *, version: VersionSpec | None = None) -> Tool | None:
        tool = await call_next(name, version=version)
        return _plain(tool) if tool else None
