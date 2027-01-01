"""Live check that the address a doctrine note prints before a tool stands in the document list and is answered by the
resource reader. The hooks run without the MCP packages, so the check runs from the Python of the installed agentihooks
command."""

import asyncio
import json
import os
import subprocess
import sys
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from scripts import tool_deps

SECTION = "CI-MANIFESTO#4.1"
TEXT = "the section of the note"
SECONDS = 60


def write_home(home: Path) -> None:
    """A profile home that keeps one numbered section, told before the first edit."""
    file = "doctrine/docs/000.md"
    row = {"id": SECTION, "group": "CI-MANIFESTO", "description": "4.1", "place": "demand", "file": file}
    section: dict[str, Any] = {"digest": "Read it first.", "triggers": ["edit"], "enforcements": [], "assets": {}}
    record: dict[str, Any] = {
        "home": str(home),
        "aliases": {},
        "docs": [row],
        "sidecar": {"sections": {SECTION: section}},
    }
    (home / "doctrine" / "docs").mkdir(parents=True)
    (home / file).write_text(TEXT)
    (home / "doctrine" / "index.json").write_text(json.dumps(record))


def noted() -> str:
    """The address in the one note of this process's home."""
    from hooks.context import doctrine_triggers

    lines = doctrine_triggers.entries()[0]["message"].splitlines()
    return next(line.removeprefix("→ ") for line in lines if line.startswith("→ "))


async def probe(home: Path) -> bool:
    """Whether the shared server lists the address of the home's note and reads the section back from it."""
    from hooks.mcp import build_server
    from hooks.mcp._session import header

    serving: Any = import_module("fastmcp.utilities.tests")
    address, server = noted(), build_server(["doctrine", "disclosure"])
    async with serving.asgi_client(server, headers={header("CLAUDE_CONFIG_DIR"): str(home)}, cache=False) as client:
        if address not in {str(found.uri) for found in await client.list_resources()}:
            return False
        return getattr((await client.read_resource(address))[0], "text", "") == TEXT


def answered() -> bool:
    """The probe, run by the interpreter the shared server runs on, in a home of its own."""
    command = [str(tool_deps.command_python() or sys.executable), "-m", "scripts.feature_checks.note_address_listed"]
    with TemporaryDirectory() as folder:
        home = Path(folder).resolve()
        write_home(home)
        env = {**os.environ, "CLAUDE_CONFIG_DIR": str(home), "AGENTIHOOKS_TARGET": "claude"}
        root = Path(__file__).resolve().parents[2]
        return subprocess.run(command, cwd=root, env=env, capture_output=True, timeout=SECONDS).returncode == 0


if __name__ == "__main__":
    sys.exit(0 if asyncio.run(probe(Path(os.environ["CLAUDE_CONFIG_DIR"]))) else 1)
