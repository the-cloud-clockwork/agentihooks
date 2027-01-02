"""Doctrine MCP category: read only access to the doctrine a rendered profile home keeps on demand, over resources."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

from hooks.mcp import _library
from hooks.mcp._library import LIBRARY
from hooks.mcp._session import env_fallback_allowed
from hooks.mcp._tags import DOCTRINE

NETWORK = "the request names no profile home that keeps doctrine"
ALWAYS_LOAD = {"anthropic/alwaysLoad": True}


def _home(home: str) -> Path | None:
    return Path(home) if home else _library.caller_root()


def unnamed() -> str:
    """Why a caller that names no home with doctrine is refused."""
    return "this session's home keeps no doctrine" if env_fallback_allowed() else NETWORK


def answer(home: str, read: Callable[[Path], dict[str, Any]]) -> dict[str, Any]:
    root = _home(home)
    if root is None:
        return {"success": False, "error": unnamed()}
    try:
        return {"success": True, "home": str(root), **read(root), **LIBRARY.notice(root)}
    except (OSError, ValueError) as exc:
        return {"success": False, "error": str(exc)}


def register(mcp: Any) -> None:
    import json

    from fastmcp import Context

    async def doctrine_reload(ctx: Context) -> str:
        from scripts.mcp_serving import watch

        await ctx.info("Reloading doctrine")
        await ctx.debug("Checking the loaded homes for changed content")
        await ctx.report_progress(0, 1, "Reloading doctrine")
        changed = await watch.refresh(ctx.fastmcp)
        await ctx.report_progress(1, 1, "Doctrine reload finished")
        return json.dumps({"success": True, "changed": changed})

    reload = "Reload changed doctrine and notify connected sessions."
    mcp.tool(output_schema=None, tags={DOCTRINE}, description=reload)(doctrine_reload)
