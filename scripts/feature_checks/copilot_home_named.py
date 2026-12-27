"""Live check that a Copilot session finds the documents and skills of its home on the shared tool server: a server is
asked with the headers the end of a Copilot install wrote, and again without the home. It is played in a new process, by
the Python of the installed agentihooks command, over a user home of its own."""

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

ROOT = Path(__file__).resolve().parents[2]
SECONDS = 60
NAME = "copilot-place"
DOCS = {"rule/one": "a rule", f"skill/{NAME}": f"---\nname: {NAME}\ndescription: A skill of this home\n---\n"}
OWN = {"doctrine://docs/rule/one", f"skill://{NAME}/SKILL.md"}


def _write(home: Path) -> None:
    """An installed home that keeps one rule and one skill."""
    from scripts.profiles import doctrine

    kept = home / doctrine.DIR
    (kept / "docs").mkdir(parents=True)
    (kept / "skills" / NAME).mkdir(parents=True)
    (kept / "skills" / NAME / "SKILL.md").write_text(DOCS[f"skill/{NAME}"])
    rows: list[dict[str, str]] = []
    for position, (key, text) in enumerate(DOCS.items()):
        file = f"{doctrine.DIR}/docs/{position:03d}.md"
        (home / file).write_text(text)
        rows.append({"id": key, "group": key, "description": key, "place": "demand", "file": file})
    (kept / doctrine.INDEX).write_text(json.dumps({"home": str(home), "aliases": {}, "docs": rows}))


def _registered(adapter: Any) -> dict[str, str]:
    """The headers of the shared server as the end of a Copilot install leaves them."""
    from scripts.profiles import installed_servers
    from scripts.targets._common import MCP_SERVER_NAME

    adapter.register_hooks_utils("")
    installed_servers.finish(adapter.name)
    return json.loads((adapter.home() / "mcp-config.json").read_text())["mcpServers"][MCP_SERVER_NAME]["headers"]


async def _listed(server: Any, headers: dict[str, str]) -> set[str]:
    serving: Any = import_module("fastmcp.utilities.tests")
    async with serving.asgi_client(server, headers=headers, cache=False) as client:
        return {str(found.uri) for found in await client.list_resources()}


def played(folder: Path) -> bool:
    """Whether the server lists the home under ``folder``, the user home of this process, to the headers its install
    wrote, and nothing of it to a Copilot that names no home."""
    from hooks.mcp import build_server
    from hooks.mcp._session import TARGET, env_fallback_allowed, header, set_env_fallback_allowed
    from scripts.targets import get_adapter

    adapter: Any = get_adapter("copilot")
    if not adapter.home().is_relative_to(folder):
        return False
    _write(adapter.home())
    headers = _registered(adapter)
    before = env_fallback_allowed()
    set_env_fallback_allowed(False)
    try:
        server = build_server(["doctrine", "disclosure"])
        named = asyncio.run(_listed(server, headers))
        unnamed = asyncio.run(_listed(server, {header(TARGET): adapter.name}))
    finally:
        set_env_fallback_allowed(before)
    return named >= OWN and not unnamed & OWN


def read() -> bool:
    """Whether it holds in a new process that carries no variable of this session."""
    with TemporaryDirectory() as folder:
        done = subprocess.run(
            [
                str(tool_deps.command_python() or sys.executable),
                "-m",
                "scripts.feature_checks.copilot_home_named",
                folder,
            ],
            cwd=ROOT,
            env={"HOME": folder, "AGENTIHOOKS_HOME": folder, "PATH": os.defpath},
            capture_output=True,
            timeout=SECONDS,
        )
    return done.returncode == 0


if __name__ == "__main__":
    sys.exit(0 if played(Path(sys.argv[1])) else 1)
