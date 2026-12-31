"""Live checks that the shared server serves the brain to no session that was refused one or is bound to another, and
that its brain tools match the trigger of the direct brain server."""

import asyncio
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

from hooks.connectors import brain
from hooks.context import tool_matcher
from hooks.mcp import _session
from scripts.swarm import brain_binding

SWARM, PERSONAL = "https://swarm-brain.example/mcp", "http://localhost:1/mcp"


def _served(status: str, address: str = SWARM, name: str = brain.NAME) -> bool:
    """Whether a session started with this binding is served the brain that its home names by a server at this address."""
    from scripts.mcp_serving import visibility

    binding = {"status": status, "mcp": SWARM}
    started: dict[str, str] = {brain_binding.VARIABLE: json.dumps(binding)} if status else {}

    def launched_with(_name: str) -> dict[str, str]:
        return started

    async def home() -> Any:
        return SimpleNamespace(root=Path(folder), connectors=brain.NAMES)

    with TemporaryDirectory() as folder, patch.object(visibility, "_home", home):
        with patch.object(_session, "launched_with", launched_with), patch.dict(os.environ, BRAIN_MCP_URL=address):
            return asyncio.run(visibility.names_connector(name))


def kept() -> bool:
    trigger = cast(Any, tool_matcher).parse(f"mcp__{brain_binding.SERVER}")
    known = trigger.matches("mcp__agentihooks__brain_kb_search") and not trigger.matches(
        "mcp__agentihooks__brain_status"
    )
    return known and _served("") and _served(brain_binding.BOUND) and not _served(brain_binding.REFUSED)


def one_brain() -> bool:
    """Whether a bound session is served the brain by a server that forwards to its own and by no other server."""
    return all(
        _served("", PERSONAL, name)
        and _served(brain_binding.BOUND, SWARM, name)
        and not _served(brain_binding.BOUND, PERSONAL, name)
        for name in brain.NAMES
    )
