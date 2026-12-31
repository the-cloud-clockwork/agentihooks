"""Live check that the shared MCP server of the installed build starts and answers a reload request: a second server on a
free port, with a state folder of its own, takes the request a rules refresh sends."""

import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts import mcp_daemon, owned_launches, tool_deps

ROOT = Path(__file__).resolve().parents[2]
SECONDS = 60
HOST = "127.0.0.1"


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind((HOST, 0))
        return probe.getsockname()[1]


def _opened(server: subprocess.Popen[bytes], port: int) -> bool:
    deadline = time.monotonic() + SECONDS
    while server.poll() is None and time.monotonic() < deadline:
        if mcp_daemon.port_open(HOST, port):
            return True
        time.sleep(0.1)
    return False


def _reloaded(port: int) -> bool:
    asked = urllib.request.Request(f"http://{HOST}:{port}{mcp_daemon.RELOAD_PATH}", data=b"", method="POST")
    direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with direct.open(asked, timeout=SECONDS) as answer:
            return json.load(answer) == {"changed": False}
    except (OSError, ValueError):
        return False


@contextmanager
def serving() -> Generator[dict[str, str] | None]:
    """A server started by the interpreter the shared one runs on: its settings once its port opens, None otherwise."""
    port = _free_port()
    with TemporaryDirectory() as folder:
        registry = owned_launches.state_home().resolve()
        record_id = owned_launches.prepare_process("proof-server", owner_pid=os.getpid(), home=registry)
        env = {
            **os.environ,
            "AGENTIHOOKS_HOME": folder,
            "AGENTIHOOKS_OWNED_REGISTRY_HOME": str(registry),
            "AGENTIHOOKS_OWNED_HOME": str(registry),
            "AGENTIHOOKS_OWNED_LAUNCH": record_id,
            "BROADCAST_FILE": str(Path(folder) / "broadcast.json"),
            "MCP_TRANSPORT": "streamable-http",
            "MCP_HOST": HOST,
            "MCP_PORT": str(port),
        }
        command = [str(tool_deps.command_python() or sys.executable), "-m", "hooks.mcp"]
        server = subprocess.Popen(command, cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            owned_launches.claim_process(record_id, server.pid, home=registry)
            yield env if _opened(server, port) else None
        finally:
            server.kill()
            server.wait()


def answered() -> bool:
    """Whether a server started by the interpreter the shared one runs on opens its port and answers a reload."""
    with serving() as env:
        return env is not None and _reloaded(int(env["MCP_PORT"]))
