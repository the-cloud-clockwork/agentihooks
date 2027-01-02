from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

from scripts.feature_checks.mcp_template_resources import home, run

TEXT = "Read the synthetic skill for this caller.\n"


async def inspect(root: Path) -> bool:
    from contextlib import AbstractAsyncContextManager
    from typing import Any, cast

    from fastmcp import Client
    from fastmcp.utilities.tests import asgi_client

    from hooks.mcp import build_server
    from hooks.mcp._session import set_env_fallback_allowed
    from scripts.profiles import doctrine

    home(root, "package:engineer")
    folder = root / doctrine.DIR
    skill = folder / "skills" / "probe"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: probe\ndescription: Synthetic skill\n---\n\n" + TEXT)
    (folder / "docs").mkdir()
    (folder / "docs" / "000.md").write_text(TEXT)
    (folder / doctrine.INDEX).write_text(
        json.dumps(
            {
                "home": str(root),
                "aliases": {},
                "docs": [
                    {
                        "id": "skill/probe",
                        "group": "skill/probe",
                        "description": "Synthetic skill",
                        "place": "demand",
                        "file": f"{doctrine.DIR}/docs/000.md",
                    }
                ],
            }
        )
    )
    set_env_fallback_allowed(False)
    server = build_server(["doctrine", "disclosure"])

    async def skill_probe() -> str:
        return TEXT

    server.prompt(skill_probe)

    connection = cast(
        AbstractAsyncContextManager[Client[Any]],
        asgi_client(server, headers={"x-agentihooks-claude-config-dir": str(root)}, cache=False),
    )
    async with connection as client:
        if "skill://probe/SKILL.md" not in {str(row.uri) for row in await client.list_resources()}:
            return False
        tools = {row.name for row in await client.list_tools()}
        if not {"list_resources", "read_resource", "list_prompts", "get_prompt"} <= tools:
            return False
        if {"resource_list", "resource_read", "prompt_get"} & tools:
            return False
        resources = await client.call_tool("list_resources", {"prefix": "skill://probe/"})
        body = await client.call_tool("read_resource", {"uri": "skill://probe/SKILL.md"})
        prompts = await client.call_tool("list_prompts", {})
        prompt = await client.call_tool("get_prompt", {"name": "skill_probe"})
        return (
            "skill://probe/SKILL.md" in str(resources.content)
            and TEXT.strip() in str(body.content)
            and "skill_probe" in str(prompts.content)
            and TEXT.strip() in str(prompt.content)
        )


def probe(root: Path) -> bool:
    return asyncio.run(inspect(root))


def read() -> bool:
    return run(__name__)


if __name__ == "__main__":
    sys.exit(0 if probe(Path(sys.argv[1])) else 1)
