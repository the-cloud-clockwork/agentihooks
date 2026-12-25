"""A FastMCP server over a folder of Markdown notes: two read tools, a resource, a prompt and a caller check.

Copy it, rename the parts and keep the shape: `build_server` composes and never opens a port, `main` serves over HTTP.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Annotated, Any

from fastmcp import FastMCP
from fastmcp.exceptions import ResourceError, ToolError
from fastmcp.server.dependencies import get_http_headers
from fastmcp.server.middleware.response_limiting import ResponseLimitingMiddleware
from mcp.types import ToolAnnotations
from pydantic import Field

INSTRUCTIONS = "Notes kept as Markdown. Call list_notes for the names, then read_note for one of them."
CALLER = "x-notes-caller"
MAX_RESULT_BYTES = 80_000
PAGE = 50
READ = ToolAnnotations(read_only_hint=True)
Name = Annotated[str, Field(description="Name of a note as list_notes shows it")]


def build_server(folder: Path, name: str = "notes") -> FastMCP[Any]:
    """The server over the notes in folder, ready for a client or for run."""
    mcp: FastMCP[Any] = FastMCP(name, instructions=INSTRUCTIONS, mask_error_details=True, list_page_size=PAGE)
    mcp.add_middleware(ResponseLimitingMiddleware(max_size=MAX_RESULT_BYTES))

    def notes() -> dict[str, Path]:
        return {path.stem: path for path in sorted(folder.glob("*.md"))}

    @mcp.tool(annotations=READ)
    def list_notes() -> list[str]:
        """List the names of all notes."""
        return list(notes())

    @mcp.tool(annotations=READ)
    def read_note(note: Name) -> str:
        """Read one note."""
        found = notes().get(note)
        if found is None:
            raise ToolError(f"no note {note}; list_notes shows the names")
        return found.read_text()

    @mcp.tool(annotations=READ)
    def whoami() -> str:
        """Return the caller the request names."""
        caller = get_http_headers().get(CALLER, "")
        if not caller or caller.startswith("${"):
            raise ToolError(f"the request names no caller: send the {CALLER} header")
        return caller

    @mcp.resource("note://{note}", mime_type="text/markdown")
    def note_text(note: str) -> str:
        """The text of one note."""
        found = notes().get(note)
        if found is None:
            raise ResourceError(f"no note {note}")
        return found.read_text()

    @mcp.prompt
    def review_note(note: str) -> str:
        """Ask for a review of one note."""
        return f"Read the note {note} with read_note, then list what is wrong or missing in it."

    return mcp


def main() -> None:
    server = build_server(Path(os.environ["NOTES_DIR"]))
    port = int(os.environ.get("NOTES_PORT", "8000"))
    server.run(transport="http", host="127.0.0.1", port=port, stateless_http=True, show_banner=False)


if __name__ == "__main__":
    main()
