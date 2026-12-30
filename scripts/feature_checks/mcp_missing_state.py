from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from collections.abc import Generator
from contextlib import contextmanager, nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts import tool_deps
from scripts.feature_checks.mcp_template_resources import _owned_run, home

ROOT = Path(__file__).resolve().parents[2]
BOOTSTRAP = """
import asyncio
import runpy
from scripts.mcp_serving import watch
watch.SECONDS = 0.05
watch.scheduled_wait = asyncio.sleep
"""


def alive(server: subprocess.Popen[bytes], seconds: float = 0.25) -> bool:
    try:
        server.wait(timeout=seconds)
    except subprocess.TimeoutExpired:
        return True
    return False


@contextmanager
def serving(
    *, marked: bool = True, extra: str = "", root: Path | None = None
) -> Generator[tuple[Path, int, subprocess.Popen[bytes]]]:
    with TemporaryDirectory() if root is None else nullcontext(str(root)) as folder, socket.socket() as reservation:
        root = Path(folder)
        state = root / "state"
        state.mkdir()
        profile = home(root / "profile", "package:engineer")
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
        reservation.close()
        env = {
            "HOME": str(root),
            "AGENTIHOOKS_HOME": str(state),
            "CLAUDE_CONFIG_DIR": str(profile),
            "GH_CONFIG_DIR": os.environ.get("GH_CONFIG_DIR", str(Path.home() / ".config" / "gh")),
            "PATH": os.defpath,
            "MCP_TRANSPORT": "http",
            "MCP_HOST": "127.0.0.1",
            "MCP_PORT": str(port),
            "MCP_CATEGORIES": "doctrine",
        }
        if marked:
            env["AGENTIHOOKS_MCP_DETACHED_STATE"] = str(state)
        command = [str(tool_deps.command_python() or sys.executable), "-c"]
        command.append(BOOTSTRAP + extra + '\nrunpy.run_module("hooks.mcp", run_name="__main__")')
        with subprocess.Popen(command, cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE) as server:
            try:
                deadline = time.monotonic() + 20
                while time.monotonic() < deadline and server.poll() is None:
                    try:
                        client = socket.create_connection(("127.0.0.1", port), timeout=0.1)
                        client.close()
                        break
                    except (ConnectionError, TimeoutError):
                        time.sleep(0.05)
                else:
                    raise RuntimeError("isolated tool server did not start")
                yield state, port, server
            finally:
                if server.poll() is None:
                    server.kill()
                server.wait()
                if server.returncode not in (0, -9) and server.stderr is not None:
                    print(server.stderr.read().decode(errors="replace"), file=sys.stderr)


def holds(root: Path | None = None) -> bool:
    with serving(root=root) as (state, port, server):
        if not alive(server):
            return False
        with socket.create_connection(("127.0.0.1", port), timeout=2) as client:
            client.sendall(b"GET /healthz HTTP/1.1\r\nHost: localhost\r\n\r\n")
            if b"200" not in client.recv(4096):
                return False
            state.rename(state.with_name("removed"))
            if not alive(server):
                return False
        try:
            return server.wait(timeout=3) == 0
        except subprocess.TimeoutExpired:
            return False


def unmarked() -> bool:
    with serving(marked=False) as (state, _port, server):
        state.rename(state.with_name("removed"))
        return alive(server)


def read() -> bool:
    with TemporaryDirectory() as folder:
        env = {
            "HOME": folder,
            "PATH": os.defpath,
            "GH_CONFIG_DIR": os.environ.get("GH_CONFIG_DIR", str(Path.home() / ".config" / "gh")),
        }
        command = [str(tool_deps.command_python() or sys.executable), "-m", __name__, folder]
        try:
            done = _owned_run(command, env)
        except subprocess.TimeoutExpired:
            return False
        if done.returncode:
            print(done.stderr.decode(errors="replace"), file=sys.stderr)
        return done.returncode == 0


if __name__ == "__main__":
    raise SystemExit(0 if holds(Path(sys.argv[1])) else 1)
