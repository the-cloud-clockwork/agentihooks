"""Live check that the installed MCP server shows the swarm culture only inside a swarm, tags its tools by category and
asks a person, never a swarm session, before conditions change. It is played in a new process, by the Python of the
installed agentihooks command."""

import asyncio
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import NamedTuple
from unittest.mock import patch

from scripts import tool_deps

ROOT = Path(__file__).resolve().parents[2]
SECONDS = 60
PERSON = {"AGENTIHOOKS_TARGET": "claude"}
IN_SWARM = {**PERSON, "AGENTIHOOKS_SWARM": "probe"}
OPERATOR_TOOLS = ("enforcement_", "condition_")


class Offer(NamedTuple):
    culture: frozenset[str]
    operator: frozenset[str]
    tools: frozenset[str]
    asking: frozenset[str]


async def _offered(session: dict[str, str]) -> Offer:
    """What the server lists for a session with these variables."""
    from fastmcp import Client

    from hooks.mcp import _tags, build_server
    from scripts.mcp_serving.visibility import ASK

    names = ("AGENTIHOOKS_TARGET", "AGENTIHOOKS_SWARM", "AGENTIHOOKS_AGENT_NAME", "AGENTIHOOKS_WORKER_RUN")
    with patch.dict(os.environ, {**dict.fromkeys(names, ""), **session}):
        async with Client(build_server(["culture", "enforcement", "conditions", "channels", "scheduler"])) as client:
            tools = {tool.name: tool.meta or {} for tool in await client.list_tools()}
            culture = [*await client.list_resource_templates(), *await client.list_prompts()]
    return Offer(
        frozenset(found.name for found in culture),
        frozenset(name for name, meta in tools.items() if _tags.OPERATOR in meta["fastmcp"]["tags"]),
        frozenset(tools),
        frozenset(name for name, meta in tools.items() if ASK.items() <= meta.items()),
    )


def probe() -> bool:
    from scripts.mcp_serving.visibility import ASKING

    person, agent = asyncio.run(_offered(PERSON)), asyncio.run(_offered(IN_SWARM))
    rules = frozenset(name for name in person.tools if name.startswith(OPERATOR_TOOLS))
    return (
        (person.culture, agent.culture) == (frozenset(), {"swarm_culture", "swarm_seat"})
        and person.operator == agent.operator == rules != frozenset()
        and (person.asking, agent.asking) == (ASKING, frozenset())
    )


def read() -> bool:
    """Whether it holds in a new process that carries none of the session's settings."""
    with TemporaryDirectory() as folder:
        done = subprocess.run(
            [str(tool_deps.command_python() or sys.executable), "-m", "scripts.feature_checks.mcp_tool_tags"],
            cwd=ROOT,
            env={"HOME": folder, "AGENTIHOOKS_HOME": folder, "PATH": os.defpath},
            capture_output=True,
            timeout=SECONDS,
        )
    return done.returncode == 0


if __name__ == "__main__":
    sys.exit(0 if probe() else 1)
