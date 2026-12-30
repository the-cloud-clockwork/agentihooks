"""Live check of the shared MCP server's content: two profile homes ask one server at the same time, and each gets its
own rule and its own skill by address and nothing of the other. The hooks run without the MCP packages, so the check
runs from the Python of the installed agentihooks command."""

import asyncio
import json
import subprocess
import sys
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from scripts import tool_deps

NAMES = ("first", "second")
INDEX = "doctrine://index"
RULES = ("doctrine://docs/rule/one", "doctrine://rule/one")
SECONDS = 60


def _write(root: Path, name: str) -> Path:
    """A home that keeps one rule and one skill, both named after it."""
    skill = f"---\nname: {name}\ndescription: The skill of {name}\n---\n"
    docs = {"rule/one": f"the rule of {name}", f"skill/{name}": skill}
    kept = root / "doctrine"
    (kept / "docs").mkdir(parents=True)
    (kept / "skills" / name).mkdir(parents=True)
    (kept / "skills" / name / "SKILL.md").write_text(skill)
    rows: list[dict[str, str]] = []
    for position, (key, text) in enumerate(docs.items()):
        file = f"doctrine/docs/{position:03d}.md"
        (root / file).write_text(text)
        rows.append({"id": key, "group": key, "description": key, "place": "demand", "file": file})
    (kept / "index.json").write_text(json.dumps({"home": str(root), "aliases": {}, "docs": rows}))
    return root


async def _own_only(server: Any, home: Path) -> bool:
    from hooks.mcp._session import header

    serving: Any = import_module("fastmcp.utilities.tests")
    name = home.name
    async with serving.asgi_client(server, headers={header("CLAUDE_CONFIG_DIR"): str(home)}, cache=False) as client:
        listed = {str(found.uri) for found in await client.list_resources()}
        if not listed.issuperset((*RULES, INDEX)):
            return False
        rules = {getattr((await client.read_resource(rule))[0], "text", "") for rule in RULES}
        index = json.loads(getattr((await client.read_resource(INDEX))[0], "text", ""))
    skills = {address for address in listed if address.endswith("/SKILL.md")}
    ids = {row["id"] for row in index["documents"]}
    return (
        rules == {f"the rule of {name}"}
        and ids == {"rule/one", f"skill/{name}"}
        and skills == {f"skill://{name}/SKILL.md"}
    )


async def probe() -> bool:
    """Whether each of the two homes was served its own content and only that."""
    from hooks.mcp import build_server
    from hooks.mcp._session import env_fallback_allowed, set_env_fallback_allowed

    before = env_fallback_allowed()
    set_env_fallback_allowed(False)
    try:
        with TemporaryDirectory() as folder:
            homes = [_write(Path(folder) / name, name) for name in NAMES]
            server = build_server(["doctrine", "disclosure"])
            return all(await asyncio.gather(*(_own_only(server, home) for home in homes)))
    finally:
        set_env_fallback_allowed(before)


def served() -> bool:
    """The probe, run by the interpreter the shared server runs on."""
    command = [str(tool_deps.command_python() or sys.executable), "-m", "scripts.feature_checks.home_by_address"]
    root = Path(__file__).resolve().parents[2]
    return subprocess.run(command, cwd=root, capture_output=True, timeout=SECONDS).returncode == 0


if __name__ == "__main__":
    sys.exit(0 if asyncio.run(probe()) else 1)
