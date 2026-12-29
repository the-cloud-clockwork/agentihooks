import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Literal
from unittest.mock import patch

from scripts import tool_deps

ROOT = Path(__file__).resolve().parents[2]
SECONDS = 60
CHANGED = {
    "notifications/resources/list_changed",
    "notifications/prompts/list_changed",
    "notifications/tools/list_changed",
}


async def _told(root: Path, mode: Literal["legacy", "2026-07-28"]) -> bool:
    from fastmcp import Client
    from fastmcp.server.providers import Provider
    from mcp.types import TextResourceContents

    from hooks.context import profile_chain
    from hooks.mcp import build_server
    from scripts.mcp_serving import lifespan
    from scripts.profiles import doctrine
    from scripts.swarm import naming

    bundle, home = root / "bundle", root / "home"
    layer = bundle / "profiles" / "sample"
    layer.mkdir(parents=True)
    (layer / "profile.yml").write_text("name: sample\n")
    sidecar = layer / "doctrine.yaml"
    first = "version: 1\nsections:\n  rule/one:\n    text: ONE\n"
    sidecar.write_text(first)
    index = home / doctrine.DIR / doctrine.INDEX
    index.parent.mkdir(parents=True)
    index.write_text(json.dumps({"docs": []}))
    rendered = index.read_bytes()
    (home / profile_chain.RENDER_STAMP).write_text(json.dumps({"chain": ["sample"], "profiles": "source"}))
    invalidated, heard_all = asyncio.Event(), asyncio.Event()
    heard: list[str] = []

    async def hear(message: Any) -> None:
        if (method := getattr(message, "method", "")) in CHANGED:
            heard.append(method)
            if set(heard) == CHANGED:
                heard_all.set()

    class Observed(Provider):
        def invalidate(self) -> None:
            invalidated.set()

    env = {
        "HOME": str(root),
        "AGENTIHOOKS_HOME": str(root / "state"),
        "AGENTIHOOKS_BUNDLE_PATH": str(bundle),
        "CLAUDE_CONFIG_DIR": str(home),
        "AGENTIHOOKS_AGENT_NAME": naming.build("engineer", "a1b2c3", 1),
        "MCP_STATELESS_HTTP": "false",
        "PATH": os.defpath,
    }
    with patch.dict(os.environ, env, clear=True):
        server = build_server(["doctrine", "disclosure"])
        server.add_provider(Observed())
        async with asyncio.timeout(10), Client(server, mode=mode, message_handler=hear) as client:
            before = {str(resource.uri) for resource in await client.list_resources()}
            if "doctrine://rule/one" not in before or "doctrine://rule/new" in before:
                return False
            await lifespan.changes(server).watching.wait()
            sidecar.write_text(first + "  rule/new:\n    text: NEW\n")
            await invalidated.wait()
            if heard:
                return False
            after = {str(resource.uri) for resource in await client.list_resources()}
            await heard_all.wait()
            [resource] = await client.read_resource("doctrine://rule/new")
            await client.list_resources()
            return (
                "doctrine://rule/new" in after
                and len(heard) == len(CHANGED)
                and isinstance(resource, TextResourceContents)
                and resource.text == "NEW"
                and index.read_bytes() == rendered
            )


def probe(root: Path) -> bool:
    try:
        return asyncio.run(_told(root / "legacy", "legacy")) and asyncio.run(_told(root / "modern", "2026-07-28"))
    except TimeoutError:
        return False


def read() -> bool:
    with TemporaryDirectory() as folder:
        done = subprocess.run(
            [str(tool_deps.command_python() or sys.executable), "-m", "scripts.feature_checks.mcp_list_change", folder],
            cwd=ROOT,
            env={"HOME": folder, "AGENTIHOOKS_HOME": folder, "PATH": os.defpath},
            capture_output=True,
            timeout=SECONDS,
        )
    return done.returncode == 0


if __name__ == "__main__":
    sys.exit(0 if probe(Path(sys.argv[1])) else 1)
