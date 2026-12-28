"""Doctrine MCP category: read only access to the doctrine a rendered profile home keeps on demand."""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from hooks.mcp._library import LIBRARY, caller_root
from hooks.mcp._session import env_fallback_allowed
from hooks.mcp._tools import tool

NETWORK = "the request names no profile home that keeps doctrine: pass home"
ALWAYS_LOAD = {"anthropic/alwaysLoad": True}
READ_HINT = {**ALWAYS_LOAD, "anthropic/maxResultSizeChars": 8_000}


def _home(home: str) -> Path | None:
    return Path(home) if home else caller_root()


def answer(home: str, read: Callable[[Path], dict[str, Any]]) -> dict[str, Any]:
    root = _home(home)
    if root is None:
        unnamed = "this session's home keeps no doctrine: pass home" if env_fallback_allowed() else NETWORK
        return {"success": False, "error": unnamed}
    try:
        return {"success": True, "home": str(root), **read(root), **LIBRARY.notice(root)}
    except (OSError, ValueError) as exc:
        return {"success": False, "error": str(exc)}


def doctrine_index(home: str = "") -> str:
    """List the rules, manifesto sections, profile sections and skills a profile home keeps on demand.

    Args:
        home: the rendered profile home; empty means the calling session's home.
    """
    from scripts.profiles import doctrine

    return json.dumps(answer(home, lambda root: {"index": doctrine.index(root)}))


def doctrine_read(id: str, home: str = "", format: str = "md", depth: int = 1) -> str:
    """Read an indexed document in Markdown, JSON or digest form at the requested subsection depth."""
    from fastmcp.exceptions import ToolError

    from scripts.mcp_serving import doctrine as disclosure
    from scripts.profiles.sidecar import DoctrineError

    def read(root: Path) -> dict[str, Any]:
        try:
            text, _mime, meta = disclosure.render(LIBRARY.home(root), id, format, depth)
        except DoctrineError as exc:
            if "unknown doctrine id" in str(exc):
                raise ToolError("unknown id; call doctrine_lookup") from exc
            raise
        except ValueError as exc:
            raise ToolError(str(exc)) from exc
        return {"id": id, "text": text, "_meta": meta}

    return json.dumps(answer(home, read), ensure_ascii=False)


def register(mcp: Any) -> None:
    from mcp.types import ToolAnnotations

    from hooks.mcp._tools import off_loop

    tool(mcp, reads=True)(doctrine_index)
    mcp.tool(output_schema=None, annotations=ToolAnnotations(read_only_hint=True), meta=READ_HINT, tags={"doctrine"})(
        off_loop(doctrine_read)
    )
