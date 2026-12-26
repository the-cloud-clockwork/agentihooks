"""Live check that the shared server serves the brain to a session that was refused none and that its brain tools match
the trigger of the direct brain server."""

import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

from hooks.connectors import brain
from hooks.context import tool_matcher
from hooks.mcp import _session
from scripts.swarm import brain_binding


def _served(status: str) -> bool:
    """Whether a session started with this binding is served the brain that its home names."""
    from scripts.mcp_serving import visibility

    started: dict[str, str] = {brain_binding.VARIABLE: json.dumps({"status": status})} if status else {}

    def launched_with(_name: str) -> dict[str, str]:
        return started

    async def home() -> Any:
        return SimpleNamespace(root=Path(folder), connectors={brain.NAME})

    with TemporaryDirectory() as folder, patch.object(visibility, "_home", home):
        with patch.object(_session, "launched_with", launched_with):
            return asyncio.run(visibility.names_connector(brain.NAME))


def kept() -> bool:
    trigger = cast(Any, tool_matcher).parse(f"mcp__{brain_binding.SERVER}")
    known = trigger.matches("mcp__agentihooks__brain_kb_search") and not trigger.matches(
        "mcp__agentihooks__brain_status"
    )
    return known and _served("") and _served(brain_binding.BOUND) and not _served(brain_binding.REFUSED)
