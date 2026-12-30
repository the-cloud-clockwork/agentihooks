from typing import Annotated

from fastmcp.exceptions import ToolError
from fastmcp.server.providers import Provider
from fastmcp.tools import Tool
from fastmcp.utilities.versions import VersionSpec
from mcp.types import ToolAnnotations
from pydantic import Field


class NotesProvider(Provider):
    def __init__(self, notes: dict[str, str]) -> None:
        super().__init__()
        self._notes = dict(notes)

    async def _list_tools(self) -> list[Tool]:
        async def lookup_note(name: Annotated[str, Field(description="Known note name")]) -> str:
            if name not in self._notes:
                raise ToolError("Unknown note; choose a name from the notes catalog")
            return self._notes[name]

        return [
            Tool.from_function(
                lookup_note,
                description="Read one known note.",
                tags={"public"},
                annotations=ToolAnnotations(read_only_hint=True, destructive_hint=False),
            )
        ]

    async def _get_tool(self, name: str, version: VersionSpec | None = None) -> Tool | None:
        if version is not None:
            return None
        return next((tool for tool in await self._list_tools() if tool.name == name), None)
