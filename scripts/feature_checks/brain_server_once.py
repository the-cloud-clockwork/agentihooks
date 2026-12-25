"""Live check that a home the shared server serves the brain to lists it once, and any other home keeps the direct one."""

import tempfile
from pathlib import Path
from typing import Any
from unittest.mock import patch

from scripts.profiles import brain_server
from scripts.swarm import brain_binding
from scripts.targets._common import MCP_SERVER_NAME

SHARED = {"type": "http", "url": "http://localhost:1/mcp", "headers": {brain_server.HOME: "${CLAUDE_CONFIG_DIR:-}"}}
SERVERS: dict[str, dict[str, Any]] = {
    MCP_SERVER_NAME: SHARED,
    brain_binding.SERVER: {"type": "http", "url": "http://localhost:2/mcp"},
}


def _listed(answer: list[str]) -> dict[str, dict[str, Any]]:
    """The servers of a home when the shared server answers with these brain tools."""

    async def ask(*_: object) -> list[str]:
        return answer

    with tempfile.TemporaryDirectory() as state, patch.object(brain_server, "_ask", ask):
        return brain_server.without_direct(SERVERS, brain_server.proxied(SERVERS, {}, Path(state)))


def lists_brain_once() -> bool:
    return _listed(["brain_kb_search"]) == {MCP_SERVER_NAME: SHARED} and _listed([]) == SERVERS
