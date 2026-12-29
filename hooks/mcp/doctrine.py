"""Doctrine MCP category: read only access to the doctrine a rendered profile home keeps on demand."""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from hooks.mcp._library import LIBRARY, caller_root
from hooks.mcp._session import env_fallback_allowed
from hooks.mcp._tags import DOCTRINE, KEEP_SHORT
from hooks.mcp._tools import tool

NETWORK = "the request names no profile home that keeps doctrine: pass home"
ALWAYS_LOAD = {"anthropic/alwaysLoad": True}
READ_HINT = {**ALWAYS_LOAD, **KEEP_SHORT}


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


def doctrine_read(id: str, home: str = "") -> str:
    """Read one doc whole: an index id, a group such as a manifesto, or a citation such as CI Manifesto §2.1.

    Args:
        id: the doc id from doctrine_index, a group id or a manifesto citation.
        home: the rendered profile home; empty means the calling session's home.
    """
    from scripts.profiles import doctrine

    return json.dumps(answer(home, lambda root: {"id": id, "text": doctrine.read(root, id)}))


def register(mcp: Any) -> None:
    from fastmcp import Context

    async def doctrine_reload(ctx: Context) -> str:
        from scripts.mcp_serving import watch

        await ctx.info("Reloading doctrine")
        await ctx.debug("Checking the loaded homes for changed content")
        await ctx.report_progress(0, 1, "Reloading doctrine")
        changed = await watch.refresh(ctx.fastmcp)
        await ctx.report_progress(1, 1, "Doctrine reload finished")
        return json.dumps({"success": True, "changed": changed})

    tool(mcp, reads=True, tags={DOCTRINE})(doctrine_index)
    tool(mcp, reads=True, tags={DOCTRINE}, meta=READ_HINT)(doctrine_read)
    reload = "Reload changed doctrine and notify connected sessions."
    mcp.tool(output_schema=None, tags={DOCTRINE}, description=reload)(doctrine_reload)
