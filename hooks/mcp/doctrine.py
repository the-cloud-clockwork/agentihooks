"""Doctrine MCP category: read only access to the doctrine a rendered profile home keeps on demand."""

import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

from hooks.mcp._session import env_fallback_allowed

NETWORK = "a network transport serves every session and cannot read the caller's home: pass home"


def _home(home: str) -> Path | None:
    if home:
        return Path(home)
    if not env_fallback_allowed():
        return None
    from scripts.profiles.doctrine import session_home

    return session_home(os.environ)


def answer(home: str, read: Callable[[Path], dict[str, Any]]) -> dict[str, Any]:
    from scripts.profiles.doctrine import DoctrineError

    root = _home(home)
    if root is None:
        error = NETWORK if not env_fallback_allowed() else "this session's home keeps no doctrine: pass home"
        return {"success": False, "error": error}
    try:
        return {"success": True, "home": str(root), **read(root)}
    except (DoctrineError, OSError) as exc:
        return {"success": False, "error": str(exc)}


def doctrine_index(home: str = "") -> str:
    """List the rules, manifesto sections, profile sections and skills a profile home keeps on demand.

    Args:
        home: the rendered profile home; under stdio empty means this session's home.
    """
    from scripts.profiles import doctrine

    return json.dumps(answer(home, lambda root: {"index": doctrine.index(root)}))


def doctrine_read(id: str, home: str = "") -> str:
    """Read one doc whole: an index id, a group such as a manifesto, or a citation such as CI Manifesto §2.1.

    Args:
        id: the doc id from doctrine_index, a group id or a manifesto citation.
        home: the rendered profile home; under stdio empty means this session's home.
    """
    from scripts.profiles import doctrine

    return json.dumps(answer(home, lambda root: {"id": id, "text": doctrine.read(root, id)}))


def register(mcp: Any) -> None:
    mcp.tool()(doctrine_index)
    mcp.tool()(doctrine_read)
