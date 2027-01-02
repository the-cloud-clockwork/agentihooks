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

    bundle = root.parent / "bundle"
    os.environ["AGENTIHOOKS_BUNDLE_PATH"] = str(bundle)
    for profile in ("installed", "other"):
        templates = bundle / "profiles" / profile / "templates" / "ci"
        templates.mkdir(parents=True)
        (templates / f"{profile}.md").write_text(f"content for {profile}\n")
    (home(root, "installed") / profile_chain.RENDER_STAMP).unlink()
    record = {"path": str(root), "profile": "installed"}
    profile_chain.state_path().write_text(json.dumps({"targets": {"global": {"claude": record}}}))
    set_env_fallback_allowed(False)
    connection = cast(
        AbstractAsyncContextManager[Client[Any]],
        asgi_client(
            build_server(["doctrine", "disclosure"]),
            headers={"x-agentihooks-claude-config-dir": str(root)},
            cache=False,
        ),
    )
    async with connection as client:
        listed = {str(row.uri) for row in await client.list_resources()}
        if not {"template://index", "template://ci/installed"} <= listed or "template://ci/other" in listed:
            return False
        index = await client.read_resource("template://index")
        names = {row["id"] for row in json.loads("".join(getattr(row, "text", "") for row in index))}
        own = await client.read_resource("template://ci/installed")
        return (
            "ci/installed" in names
            and "ci/other" not in names
            and "".join(getattr(row, "text", "") for row in own) == "content for installed\n"
        )


def probe(root: Path) -> bool:
    return asyncio.run(inspect(root))


def read() -> bool:
    return run(__name__)


if __name__ == "__main__":
    sys.exit(0 if probe(Path(sys.argv[1])) else 1)
