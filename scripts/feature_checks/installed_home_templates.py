"""Session check that a home the installer wrote, which has no render stamp, is served the template index and the
templates of its recorded profile, and none of a profile it was not installed with."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

from scripts.feature_checks.mcp_template_resources import home, run


async def inspect(root: Path) -> bool:
    from contextlib import AbstractAsyncContextManager
    from typing import Any, cast

    from fastmcp import Client
    from fastmcp.utilities.tests import asgi_client

    from hooks.context import profile_chain
    from hooks.mcp import build_server
    from hooks.mcp._session import set_env_fallback_allowed

    state = profile_chain.state_path()
    if state.parent.resolve() != root.parent.resolve():
        return False
    bundle = root.parent / "bundle"
    os.environ["AGENTIHOOKS_BUNDLE_PATH"] = str(bundle)
    homes = {"first": root, "second": root.parent / "other"}
    for profile, folder in homes.items():
        templates = bundle / "profiles" / profile / "templates" / "ci"
        templates.mkdir(parents=True)
        (templates / f"{profile}.md").write_text(f"content for {profile}\n")
        (home(folder, profile) / profile_chain.RENDER_STAMP).unlink()
    records = {
        target: {"path": str(folder), "profile": profile}
        for target, (profile, folder) in zip(("claude", "codex"), homes.items())
    }
    state.write_text(json.dumps({"targets": {"global": records}}))
    set_env_fallback_allowed(False)
    server = build_server(["doctrine", "disclosure"])
    for profile, other in (("first", "second"), ("second", "first")):
        connection = cast(
            AbstractAsyncContextManager[Client[Any]],
            asgi_client(server, headers={"x-agentihooks-claude-config-dir": str(homes[profile])}, cache=False),
        )
        async with connection as client:
            listed = {str(row.uri) for row in await client.list_resources()}
            if not {"template://index", f"template://ci/{profile}"} <= listed or f"template://ci/{other}" in listed:
                return False
            index = await client.read_resource("template://index")
            names = {row["id"] for row in json.loads("".join(getattr(row, "text", "") for row in index))}
            if f"ci/{profile}" not in names or f"ci/{other}" in names:
                return False
            own = await client.read_resource(f"template://ci/{profile}")
            if "".join(getattr(row, "text", "") for row in own) != f"content for {profile}\n":
                return False
    return True


def probe(root: Path) -> bool:
    return asyncio.run(inspect(root))


def read() -> bool:
    return run(__name__)


if __name__ == "__main__":
    sys.exit(0 if probe(Path(sys.argv[1])) else 1)
