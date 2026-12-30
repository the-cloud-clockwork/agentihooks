from __future__ import annotations

import asyncio
import json
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from tempfile import TemporaryDirectory

from hooks.proc import _process
from scripts import tool_deps

ROOT = Path(__file__).resolve().parents[2]
SECONDS = 30


def home(root: Path, chain: str) -> Path:
    from hooks.context import profile_chain
    from scripts.profiles import doctrine

    folder = root / doctrine.DIR
    folder.mkdir(parents=True, exist_ok=True)
    (folder / doctrine.INDEX).write_text(json.dumps({"home": str(root), "aliases": {}, "docs": []}))
    (root / profile_chain.RENDER_STAMP).write_text(json.dumps({"chain": [chain]}))
    return root


async def inspect(root: Path) -> bool:
    from contextlib import AbstractAsyncContextManager
    from typing import Any, cast

    from fastmcp import Client
    from fastmcp.utilities.tests import asgi_client

    from hooks.mcp import build_server
    from hooks.mcp._session import set_env_fallback_allowed
    from scripts.mcp_serving.templates import TEMPLATE

    bundle = root.parent / "bundle"
    os.environ["AGENTIHOOKS_BUNDLE_PATH"] = str(bundle)
    homes = [home(root, "first"), home(root.parent / "other", "second")]
    for folder in homes:
        chain = "first" if folder == root else "second"
        templates = bundle / "profiles" / chain / "templates" / "ci"
        templates.mkdir(parents=True)
        (templates / f"{chain}.md").write_text(f"content for {chain}\n")
    set_env_fallback_allowed(False)
    server = build_server(["doctrine", "disclosure"])
    for folder, chain, other in ((homes[0], "first", "second"), (homes[1], "second", "first")):
        connection = cast(
            AbstractAsyncContextManager[Client[Any]],
            asgi_client(server, headers={"x-agentihooks-claude-config-dir": str(folder)}, cache=False),
        )
        async with connection as client:
            listed = await client.list_resource_templates()
            if TEMPLATE not in {row.uri_template for row in listed}:
                return False
            own = await client.read_resource(f"template://ci/{chain}")
            if "".join(getattr(row, "text", "") for row in own) != f"content for {chain}\n":
                return False
            try:
                await client.read_resource(f"template://ci/{other}")
            except Exception:
                pass
            else:
                return False
    return True


def probe(root: Path) -> bool:
    return asyncio.run(inspect(root))


def _owned_run(command: list[str], env: dict[str, str]) -> subprocess.CompletedProcess[bytes]:
    with subprocess.Popen(
        command, cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True
    ) as process:
        identity = _process(process.pid, Path("/proc"))
        try:
            stdout, stderr = process.communicate(timeout=SECONDS)
        except subprocess.TimeoutExpired:
            for requested in (signal.SIGTERM, signal.SIGKILL):
                current = _process(process.pid, Path("/proc"))
                if (
                    identity is None
                    or current is None
                    or current.start_time != identity.start_time
                    or current.pgid != process.pid
                ):
                    print("Proof group kept: launch identity unavailable or changed", file=sys.stderr)
                    break
                print(
                    json.dumps({"pid": process.pid, "reason": "proof runner timed out", "signal": requested.name}),
                    file=sys.stderr,
                )
                with suppress(ProcessLookupError):
                    os.killpg(process.pid, requested)
                if requested == signal.SIGTERM:
                    time.sleep(1)
            process.communicate(timeout=2)
            raise
        assert process.returncode is not None
        return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)


def run(module: str, *, cleanup: Callable[[Path, str], None] | None = None) -> bool:
    with TemporaryDirectory() as folder:
        env = {
            "HOME": folder,
            "AGENTIHOOKS_HOME": folder,
            "XDG_CONFIG_HOME": str(Path(folder, "config")),
            "XDG_STATE_HOME": str(Path(folder, "state")),
            "XDG_CACHE_HOME": str(Path(folder, "cache")),
            "GH_CONFIG_DIR": os.environ.get("GH_CONFIG_DIR", str(Path.home() / ".config" / "gh")),
            "PATH": os.defpath,
        }
        reason = "proof runner ended"
        try:
            command = [str(tool_deps.command_python() or sys.executable), "-m", module, str(Path(folder, "profile"))]
            if cleanup is None:
                done = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, timeout=SECONDS)
            else:
                done = _owned_run(command, env)
        except subprocess.TimeoutExpired:
            reason = "proof runner timed out"
            return False
        finally:
            if cleanup is not None:
                cleanup(Path(folder, "profile"), reason)
    if done.returncode:
        print(done.stdout.decode(errors="replace"), done.stderr.decode(errors="replace"), file=sys.stderr)
    return done.returncode == 0


def read() -> bool:
    return run(__name__)


if __name__ == "__main__":
    sys.exit(0 if probe(Path(sys.argv[1])) else 1)
