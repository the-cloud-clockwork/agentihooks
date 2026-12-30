"""Live check that the shared MCP server of the installed build starts with only what its first answer needs: a second
server on a free port lists every tool, and no client of a proxied connector is loaded by then."""

import json
import os
import socket
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from scripts import tool_deps

ROOT = Path(__file__).resolve().parents[2]
SECONDS = 60
HOST = "127.0.0.1"
OWN_SETTINGS = ("AGENTIHOOKS_", "ALLOWED_TOOLS", "MCP_")
FIRST_LIST = """
import http.client, json, os, runpy, sys, threading, time

def asked():
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": "2025-06-18",
    }
    while True:
        try:
            server = http.client.HTTPConnection(os.environ["MCP_HOST"], int(os.environ["MCP_PORT"]), timeout=30)
            server.request("POST", "/mcp", body, headers)
            return server.getresponse().read().decode()
        except ConnectionRefusedError:
            time.sleep(0.05)

def report():
    try:
        said = next(line for line in asked().splitlines() if line.startswith(("{", "data: {")))
        client = [name for name in sys.modules if name.startswith("fastmcp.client") or name.endswith("providers.proxy")]
        from hooks.mcp import ALL_CATEGORIES, build_server, tool_names

        listed = [tool["name"] for tool in json.loads(said.removeprefix("data: "))["result"]["tools"]]
        offered = {category: tool_names(build_server([category])) for category in ALL_CATEGORIES}
        print(json.dumps({"listed": listed, "offered": offered, "client": client}), flush=True)
    finally:
        os._exit(0)

threading.Thread(target=report, daemon=True).start()
runpy.run_module("hooks.mcp", run_name="__main__")
"""


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind((HOST, 0))
        return probe.getsockname()[1]


def first_list(home: Path) -> dict[str, Any]:
    """What a new server lists first, what each category offers on its own, and the proxy client modules loaded."""
    kept = {key: value for key, value in os.environ.items() if not key.startswith(OWN_SETTINGS)}
    own = {
        "AGENTIHOOKS_HOME": str(home),
        "BROADCAST_FILE": str(home / "broadcast.json"),
        "HOME": str(home),
        "MCP_HOST": HOST,
        "MCP_PORT": str(_free_port()),
    }
    done = subprocess.run(
        [str(tool_deps.command_python() or sys.executable), "-c", FIRST_LIST],
        cwd=ROOT,
        env=kept | own,
        capture_output=True,
        text=True,
        timeout=SECONDS,
        check=True,
    )
    return json.loads(done.stdout.splitlines()[-1])


def lean() -> bool:
    """Whether the first list holds every tool of every category while no proxy client is loaded."""
    with TemporaryDirectory() as folder:
        said = first_list(Path(folder))
    every = sorted({name for names in said["offered"].values() for name in names})
    return bool(every) and sorted(said["listed"]) == every and said["client"] == []
