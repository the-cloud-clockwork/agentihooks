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
from tempfile import TemporaryDirectory, TemporaryFile

from hooks.proc import Process
from hooks.proc import find as _process
from scripts import owned_exec, owned_launches, tool_deps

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


def _end_group(pid: int, identity: Process | None, reason: str) -> bool:
    for requested in (signal.SIGTERM, signal.SIGKILL):
        current = _process(pid, Path("/proc"))
        if identity is None or current is None or current.start_time != identity.start_time or current.pgid != pid:
            print(
                json.dumps({"pid": pid, "reason": reason, "action": "kept: launch identity unavailable or changed"}),
                file=sys.stderr,
            )
            return False
        print(json.dumps({"pid": pid, "reason": reason, "signal": requested.name}), file=sys.stderr)
        with suppress(ProcessLookupError):
            os.killpg(pid, requested)  # NOSONAR
        if requested == signal.SIGTERM:
            time.sleep(1)
    return True


def _owned_run(command: list[str], env: dict[str, str]) -> subprocess.CompletedProcess[bytes]:
    with TemporaryFile() as output, TemporaryFile() as errors:
        argv, environment = owned_exec.command(command, kind="bounded-child", env=env, stdio=False)
        child = subprocess.Popen(
            argv,
            cwd=ROOT,
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=errors,
            start_new_session=True,
        )
        identity = _process(child.pid, Path("/proc"))
        deadline = time.monotonic() + SECONDS
        exited = False
        while True:
            try:
                exited = os.waitid(os.P_PID, child.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None
            except ChildProcessError:
                exited = True
            if exited or time.monotonic() >= deadline:
                break
            time.sleep(0.02)
        reason = "proof runner ended" if exited else "proof runner timed out"
        stopped = _end_group(child.pid, identity, reason)
        if not stopped and not exited:
            raise subprocess.TimeoutExpired(command, SECONDS)
        try:
            code = child.wait(timeout=2)
        except subprocess.TimeoutExpired:
            print(
                json.dumps({"pid": child.pid, "reason": reason, "action": "kept: process did not end in time"}),
                file=sys.stderr,
            )
            raise
        if not exited:
            raise subprocess.TimeoutExpired(command, SECONDS)
        output.seek(0)
        errors.seek(0)
        return subprocess.CompletedProcess(command, code if stopped else 1, output.read(), errors.read())


def run(module: str, *, cleanup: Callable[[Path, str], None] | None = None, owned: bool = False) -> bool:
    with TemporaryDirectory() as folder:
        env = {
            "HOME": folder,
            "AGENTIHOOKS_HOME": folder,
            "AGENTIHOOKS_OWNED_REGISTRY_HOME": str(owned_launches.state_home().resolve()),
            "XDG_CONFIG_HOME": str(Path(folder, "config")),
            "XDG_STATE_HOME": str(Path(folder, "state")),
            "XDG_CACHE_HOME": str(Path(folder, "cache")),
            "GH_CONFIG_DIR": os.environ.get("GH_CONFIG_DIR", str(Path.home() / ".config" / "gh")),
            "PATH": os.defpath,
        }
        reason = "proof runner ended"
        try:
            command = [str(tool_deps.command_python() or sys.executable), "-m", module, str(Path(folder, "profile"))]
            if cleanup is None and not owned:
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
