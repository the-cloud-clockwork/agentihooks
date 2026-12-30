import asyncio
from importlib.metadata import version
from pathlib import Path
from typing import Annotated

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field


def build_server(root: Path, distribution: str = "agentihooks") -> FastMCP:
    folder = root.resolve()
    server = FastMCP(
        "runbooks",
        version=version(distribution),
        instructions="Read bounded runbooks by relative path. Start with read_runbook; paths stay within the runbook root.",
        on_duplicate="error",
        mask_error_details=True,
        list_page_size=50,
    )

    async def content(path: str) -> str:
        candidate = Path(path)
        target = (folder / candidate).resolve()
        if candidate.is_absolute() or not target.is_relative_to(folder) or not target.is_file():
            raise ToolError("Unknown runbook; choose a relative file inside the runbook root")
        text = await asyncio.to_thread(target.read_text)
        return text if len(text) <= 4000 else f"{text[:4000]}\n[truncated]"

    @server.tool(
        description="Read a runbook by relative path.",
        annotations=ToolAnnotations(read_only_hint=True, destructive_hint=False),
    )
    async def read_runbook(path: Annotated[str, Field(description="Relative runbook path")]) -> str:
        return await content(path)

    @server.resource("runbook://{path*}", mime_type="text/markdown")
    async def runbook(path: str) -> str:
        return await content(path)

    return server
