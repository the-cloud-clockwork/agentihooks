from __future__ import annotations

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
NAME = "copilot-role-place"
RULE = "The rendered role owns this rule.\n"
SKILL = f"---\nname: {NAME}\ndescription: A skill of the rendered role\n---\n\nRole skill content.\n"
DOCS = {"doctrine://docs/rule/one": RULE, f"skill://{NAME}/SKILL.md": SKILL}


def _write(bundle: Path) -> None:
    profile = bundle / "profiles" / "engineer"
    rules = profile / ".claude" / "rules"
    skills = profile / ".claude" / "skills" / NAME
    rules.mkdir(parents=True)
    skills.mkdir(parents=True)
    (profile / "profile.yml").write_text(
        f"name: engineer\nextends: [package:engineer]\ndisclosure:\n  skills: [{NAME}]\n"
    )
    (rules / "one.md").write_text(RULE)
    (skills / "SKILL.md").write_text(SKILL)


async def _answers(server: Any, headers: dict[str, str]) -> dict[str, str]:
    serving: Any = import_module("fastmcp.utilities.tests")
    async with serving.asgi_client(server, headers=headers, cache=False) as client:
        listed = {str(found.uri) for found in await client.list_resources()}
        return {uri: str((await client.read_resource(uri))[0].text) for uri in DOCS if uri in listed}


def played(folder: Path) -> bool:
    from hooks.mcp import build_server
    from hooks.mcp._library import OWN_HOME
    from hooks.mcp._session import TARGET, env_fallback_allowed, header, set_env_fallback_allowed
    from scripts.claude_config import claude_home
    from scripts.profiles import render
    from scripts.targets.copilot_target import copilot_home

    bundle = folder / "bundle"
    if Path.home().resolve() != folder.resolve() or os.environ.get("AGENTIHOOKS_BUNDLE_PATH") != str(bundle):
        return False
    if not all(
        path.resolve().is_relative_to(folder.resolve())
        for path in (render.rendered_root(), claude_home(), copilot_home())
    ):
        return False
    _write(bundle)
    home = render.render_copilot("engineer")
    if home is None:
        return False
    headers = json.loads((home / "mcp-config.json").read_text())["mcpServers"]["agentihooks"]["headers"]
    if headers.get(header(OWN_HOME["copilot"])) != str(home):
        return False
    before = env_fallback_allowed()
    set_env_fallback_allowed(False)
    try:
        server = build_server(["doctrine", "disclosure"])
        named = asyncio.run(_answers(server, headers))
        unnamed = asyncio.run(_answers(server, {header(TARGET): "copilot"}))
    finally:
        set_env_fallback_allowed(before)
    return named == DOCS and not unnamed


def read() -> bool:
    with TemporaryDirectory() as folder:
        done = subprocess.run(
            [
                str(tool_deps.command_python() or sys.executable),
                "-m",
                "scripts.feature_checks.copilot_role_home",
                folder,
            ],
            cwd=ROOT,
            env={
                "HOME": folder,
                "AGENTIHOOKS_HOME": folder,
                "AGENTIHOOKS_BUNDLE_PATH": str(Path(folder) / "bundle"),
                "PATH": os.defpath,
            },
            capture_output=True,
            timeout=SECONDS,
        )
    return done.returncode == 0


if __name__ == "__main__":
    sys.exit(0 if played(Path(sys.argv[1])) else 1)
