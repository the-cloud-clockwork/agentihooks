"""Doctrine MCP category: read only access to the doctrine a rendered profile home keeps on demand."""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from hooks.mcp._library import LIBRARY
from hooks.mcp._session import caller_environ, env_fallback_allowed

NETWORK = "the request names no profile home that keeps doctrine: pass home"
ALWAYS_LOAD = {"anthropic/alwaysLoad": True}
READ_HINT = {**ALWAYS_LOAD, "anthropic/maxResultSizeChars": 8_000}


def _home(home: str) -> Path | None:
    from scripts.profiles.doctrine import session_home

    return Path(home) if home else session_home(caller_environ())


def answer(home: str, read: Callable[[Path], dict[str, Any]]) -> dict[str, Any]:
    from scripts.profiles.doctrine import DoctrineError

    root = _home(home)
    if root is None:
        unnamed = "this session's home keeps no doctrine: pass home" if env_fallback_allowed() else NETWORK
        return {"success": False, "error": unnamed}
    try:
        return {"success": True, "home": str(root), **read(root), **LIBRARY.notice(root)}
    except (DoctrineError, OSError) as exc:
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
    mcp.tool(output_schema=None)(doctrine_index)
    mcp.tool(output_schema=None, meta=READ_HINT)(doctrine_read)
