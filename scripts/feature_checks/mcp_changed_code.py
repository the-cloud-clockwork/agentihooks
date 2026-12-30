"""Live check that the shared MCP server never mixes two states of its code: a second server runs from a copy of the
installed build, the copy changes the way a pull changes a checkout, and the calls that follow are read."""

import http.client
import json
import os
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from scripts import mcp_daemon, tool_deps

ROOT = Path(__file__).resolve().parents[2]
SECONDS = 60
HOST = "127.0.0.1"
PACKAGES = ("hooks", "scripts", "profiles")
LOADED_AT_START = "scripts/events/config.py"
LOADED_BY_THE_CALL = "hooks/context/enforcement.py"
ADDED = "added_by_the_pull"
RESTARTS = "server restarts"
ANSWERED = '"success": true'
COPY = """
import shutil
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

root, *packages = sys.argv[1:]
unused = shutil.ignore_patterns("__pycache__", "node_modules")
with TemporaryDirectory() as home:
    for package in packages:
        shutil.copytree(Path(root, package), Path(home, "project", package), ignore=unused)
    print(home, flush=True)
    sys.stdin.read()
"""


@contextmanager
def copied() -> Generator[Path]:
    """A new home whose project folder is a copy of the project a check may change.

    Another process writes and removes it, since the audit hooks of a test process see every file call."""
    command = [sys.executable, "-I", "-c", COPY, str(ROOT), *PACKAGES]
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as copier:
        home = copier.stdout.readline().strip() if copier.stdout else ""
        if not home:
            raise RuntimeError("the copy of the project was not made")
        yield Path(home)


def pull(root: Path) -> None:
    """Add a name to a module the server loaded when it started, and its import to one that only a tool call loads."""
    with (root / LOADED_AT_START).open("a") as file:
        file.write(f"\n{ADDED} = True\n")
    with (root / LOADED_BY_THE_CALL).open("a") as file:
        file.write(f"\nfrom scripts.events.config import {ADDED}\n")


def called(port: int) -> str:
    """The text enforcement_list answers, or an empty one while the server is not there or leaves in the middle of it."""
    params: dict[str, Any] = {"name": "enforcement_list", "arguments": {}}
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params}
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    connection = http.client.HTTPConnection(HOST, port, timeout=SECONDS)
    try:
        connection.request("POST", "/mcp", json.dumps(body), headers)
        answer = connection.getresponse()
        text = answer.read().decode()
    except (OSError, http.client.HTTPException):
        return ""
    finally:
        connection.close()
    if answer.status != http.client.OK:
        return ""
    data = next(line.removeprefix("data: ") for line in text.splitlines() if line.startswith("data: "))
    return json.loads(data)["result"]["content"][0]["text"]


def _soon(holds: Callable[[], bool]) -> bool:
    deadline = time.monotonic() + SECONDS
    while time.monotonic() < deadline:
        if holds():
            return True
        time.sleep(0.05)
    return False


@contextmanager
def serving() -> Generator[tuple[Path, int, subprocess.Popen[bytes]]]:
    """A server that runs from a copy of the project: the copy, its port and its process, once it took the time to
    start."""
    with socket.socket() as probe:
        probe.bind((HOST, 0))
        port = probe.getsockname()[1]
    with copied() as home:
        root = home / "project"
        env = {
            "PATH": os.environ["PATH"],
            "HOME": str(home),
            "MCP_TRANSPORT": "streamable-http",
            "MCP_HOST": HOST,
            "MCP_PORT": str(port),
        }
        command = [str(tool_deps.command_python() or sys.executable), "-m", "hooks.mcp"]
        server = subprocess.Popen(command, cwd=root, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            _soon(lambda: mcp_daemon.port_open(HOST, port))
            yield root, port, server
        finally:
            server.kill()
            server.wait()


def replayed() -> tuple[str, bool]:
    """What the first call after a pull answers, and whether the same process then restarts and answers from the new
    code."""
    with serving() as (root, port, server):
        pull(root)
        first = called(port)
        answers = RESTARTS in first and _soon(lambda: ANSWERED in called(port))
        return first, answers and server.poll() is None


def linked() -> bool:
    """Whether the server answers a call after a file it loaded got a hard link and lost it."""
    with serving() as (root, port, _server):
        link = root / "linked.py"
        link.hardlink_to(root / LOADED_AT_START)
        link.unlink()
        return ANSWERED in called(port)


def one_state() -> bool:
    """Whether the first call after a pull says that the server restarts and the next ones answer from the new code."""
    first, later = replayed()
    return RESTARTS in first and later
