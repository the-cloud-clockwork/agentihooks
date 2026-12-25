"""Live check that the shared MCP server never mixes two states of its code: a second server runs from a copy of the
installed build, the copy changes the way a pull changes a checkout, and the calls that follow are read."""

import http.client
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from scripts import mcp_daemon, tool_deps

ROOT = Path(__file__).resolve().parents[2]
SECONDS = 60
HOST = "127.0.0.1"
PACKAGES = ("hooks", "scripts", "profiles")
LOADED_AT_START = "scripts/events/config.py"
LOADED_BY_THE_CALL = "hooks/context/broadcast.py"
ADDED = "added_by_the_pull"


def copied(folder: Path) -> Path:
    """A copy of the project whose files a check may change."""
    for package in PACKAGES:
        shutil.copytree(ROOT / package, folder / package, ignore=shutil.ignore_patterns("__pycache__", "node_modules"))
    return folder


def pull(root: Path) -> None:
    """Add a name to a module the server loaded when it started, and its import to one that only a tool call loads."""
    with (root / LOADED_AT_START).open("a") as file:
        file.write(f"\n{ADDED} = True\n")
    with (root / LOADED_BY_THE_CALL).open("a") as file:
        file.write(f"\nfrom scripts.events.config import {ADDED}\n")


def called(port: int) -> str:
    """The text channel_list answers, or an empty one while the server is not there or leaves in the middle of it."""
    params: dict[str, Any] = {"name": "channel_list", "arguments": {}}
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
        time.sleep(0.2)
    return False


def replayed() -> tuple[str, bool]:
    """What the first call after a pull answers, and whether the same process then answers from the new code."""
    with socket.socket() as probe:
        probe.bind((HOST, 0))
        port = probe.getsockname()[1]
    with TemporaryDirectory() as folder:
        root = copied(Path(folder) / "project")
        env = {
            "PATH": os.environ["PATH"],
            "HOME": folder,
            "MCP_TRANSPORT": "streamable-http",
            "MCP_HOST": HOST,
            "MCP_PORT": str(port),
        }
        command = [str(tool_deps.command_python() or sys.executable), "-m", "hooks.mcp"]
        server = subprocess.Popen(command, cwd=root, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            if not _soon(lambda: mcp_daemon.port_open(HOST, port)):
                return "", False
            pull(root)
            first = called(port)
            return first, _soon(lambda: '"success": true' in called(port)) and server.poll() is None
        finally:
            server.kill()
            server.wait()


def one_state() -> bool:
    """Whether the first call after a pull says that the server restarts and the next ones answer from the new code."""
    first, later = replayed()
    return "server restarts" in first and later
