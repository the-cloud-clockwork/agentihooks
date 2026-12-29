"""Live check that the installed build asks before all enforcements are cleared, refuses a client that cannot ask, and
declines a question of an MCP server in a swarm pane while the operator is away. It is played in a new process, by the
Python of the installed agentihooks command, over a state home of its own."""

import asyncio
import contextlib
import io
import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Literal, cast
from unittest.mock import patch

from scripts import tool_deps

ROOT = Path(__file__).resolve().parents[2]
SECONDS = 60
SESSION = "probe-elicitation"
EVENT = "Elicitation"


def _declined(folder: Path, seat: dict[str, str]) -> bool:
    """Whether the hook declines a question in a session with these variables, asked through its event table."""
    from hooks import hook_manager

    out = io.StringIO()
    names = ("AGENTIHOOKS_SWARM", "AGENTIHOOKS_SWARM_TASK", "AGENTIHOOKS_AGENT_NAME")
    values = {**dict.fromkeys(names, ""), "LEDGER_DIR": str(folder), **seat}
    with patch.dict(os.environ, values), contextlib.redirect_stdout(out):
        cast(Any, hook_manager).EVENT_HANDLERS[EVENT]({"hook_event_name": EVENT, "session_id": SESSION})
    said = out.getvalue().strip()
    return bool(said) and json.loads(said)["hookSpecificOutput"] == {"hookEventName": EVENT, "action": "decline"}


def _hook_holds(folder: Path) -> bool:
    from scripts.install import PROFILES_DIR
    from scripts.swarm import naming

    base = json.loads((PROFILES_DIR / "_base" / "settings.base.json").read_text())
    worker, master = (
        {"AGENTIHOOKS_SWARM": "probe", "AGENTIHOOKS_AGENT_NAME": naming.build(kind, "a1b2c3", 1)}
        for kind in ("engineer", "master")
    )
    panes = (_declined(folder, worker), _declined(folder, master), _declined(folder, {}))
    return EVENT in base["hooks"] and panes == (True, False, False)


async def _cleared(mode: str, action: Literal["accept", "decline"] | None) -> bool:
    """Whether a clear of all enforcements went through for a client whose user answers so, or who has no user."""
    from fastmcp import Client
    from fastmcp.client.elicitation import ElicitResult

    from hooks.mcp import build_server
    from scripts import mcp_client

    async def user(*_question: object) -> Any:
        return ElicitResult(action=action or "decline", content={"value": True} if action == "accept" else None)

    async with Client(build_server(["enforcement"]), mode=mode, elicitation_handler=user if action else None) as client:
        await client.call_tool_mcp("enforcement_set", {"message": "probe"})
        reply = json.loads(mcp_client.texts(await client.call_tool_mcp("enforcement_clear", {}))[0])
        left = json.loads(mcp_client.texts(await client.call_tool_mcp("enforcement_list", {}))[0])
    return reply["success"] is True and left["count"] == 0


async def _tool_holds() -> bool:
    answers = [await _cleared(mode, action) for mode in ("legacy", "auto") for action in (None, "decline", "accept")]
    return answers == [False, False, True] * 2


def probe(folder: Path) -> bool:
    return _hook_holds(folder) and asyncio.run(_tool_holds())


def read() -> bool:
    """Whether it holds in a new process that carries none of the session's settings."""
    with TemporaryDirectory() as folder:
        done = subprocess.run(
            [
                str(tool_deps.command_python() or sys.executable),
                "-m",
                "scripts.feature_checks.elicitation_guard",
                folder,
            ],
            cwd=ROOT,
            env={"HOME": folder, "AGENTIHOOKS_HOME": folder, "PATH": os.defpath},
            capture_output=True,
            timeout=SECONDS,
        )
    return done.returncode == 0


if __name__ == "__main__":
    sys.exit(0 if probe(Path(sys.argv[1])) else 1)
