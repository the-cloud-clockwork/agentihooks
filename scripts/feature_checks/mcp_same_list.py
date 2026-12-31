"""Live check that the shared tool server of the installed build tells its sessions nothing when the files of a profile
home or of a source layer are written again with the same content, and tells them once when a rule is added. It is
played in a new process, by the Python of the installed agentihooks command, over a made up home."""

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

from scripts import tool_deps

if TYPE_CHECKING:
    from mcp.server.subscriptions import ServerEvent

ROOT = Path(__file__).resolve().parents[2]
SECONDS = 60
TOLD_SECONDS = 45
SETTLE = 0.2
KINDS = 3
RULE = "version: 1\nsections:\n  rule/one:\n    text: ONE\n"


async def _told(root: Path) -> list[int]:
    """How many list changes a session heard after the same content was written again, and after a rule was added."""
    from fastmcp.server.providers import Provider

    from hooks.context import profile_chain
    from hooks.mcp import build_server
    from scripts.mcp_serving import lifespan, watch
    from scripts.profiles import doctrine

    layer, home = root / "bundle" / "profiles" / "sample", root / "home"
    layer.mkdir(parents=True)
    (layer / "profile.yml").write_text("name: sample\n")
    sidecar = layer / "doctrine.yaml"
    sidecar.write_text(RULE)
    index = home / doctrine.DIR / doctrine.INDEX
    index.parent.mkdir(parents=True)
    index.write_text(json.dumps({"docs": []}))
    (home / profile_chain.RENDER_STAMP).write_text(json.dumps({"chain": ["sample"], "profiles": "source"}))
    os.environ[doctrine.HOMES[0]] = str(home)
    os.environ["AGENTIHOOKS_BUNDLE_PATH"] = str(root / "bundle")
    invalidated, heard = asyncio.Event(), list[str]()

    class Observed(Provider):
        def invalidate(self) -> None:
            invalidated.set()

    def hear(event: "ServerEvent") -> None:
        heard.append(type(event).__name__)

    server = build_server(["doctrine"])
    server.add_provider(Observed())
    bus = server._mcp_server.subscriptions  # pyright: ignore[reportPrivateUsage]
    if bus is None:
        return []
    bus.subscribe(hear)
    watch.LIBRARY.home(home)
    counts: list[int] = []
    async with asyncio.timeout(TOLD_SECONDS), lifespan.source_lifespan(server):
        await lifespan.changes(server).watching.wait()
        for text in (RULE + "# the same rules\n", RULE + "  rule/new:\n    text: NEW\n"):
            invalidated.clear()
            index.write_bytes(index.read_bytes())
            sidecar.write_text(text)
            await invalidated.wait()
            await watch.refresh(server)
            await asyncio.sleep(SETTLE)
            counts.append(len(heard))
    return counts


def probe(root: Path) -> bool:
    try:
        return asyncio.run(_told(root)) == [0, KINDS]
    except TimeoutError:
        return False


def read() -> bool:
    """Whether it holds in a new process that carries none of the session's settings."""
    with TemporaryDirectory() as folder:
        done = subprocess.run(
            [str(tool_deps.command_python() or sys.executable), "-m", "scripts.feature_checks.mcp_same_list", folder],
            cwd=ROOT,
            env={"HOME": folder, "AGENTIHOOKS_HOME": folder, "PATH": os.defpath},
            capture_output=True,
            timeout=SECONDS,
        )
    return done.returncode == 0


if __name__ == "__main__":
    sys.exit(0 if probe(Path(sys.argv[1])) else 1)
