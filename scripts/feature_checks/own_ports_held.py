"""Live check that the installed build keeps the ports of a masters home: its hold refuses the ports to any other socket
while no server runs and lets the home's own server bind, and a listener of another container is named."""

import os
import socket
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts import local_secret, mcp_daemon, port_owner, tool_deps

ROOT = Path(__file__).resolve().parents[2]
HOST = "127.0.0.1"
SECONDS = 60


def _two_ports() -> list[int]:
    with socket.socket() as one, socket.socket() as two:
        for free in (one, two):
            free.bind((HOST, 0))
        return [one.getsockname()[1], two.getsockname()[1]]


def _closed(port: int) -> bool:
    """Whether the port refuses a client and every socket that does not belong to the home."""
    for options in ((), (socket.SO_REUSEADDR,)):
        with socket.socket() as other:
            for option in options:
                other.setsockopt(socket.SOL_SOCKET, option, 1)
            try:
                other.bind((HOST, port))
            except OSError:
                continue
            return False
    return not mcp_daemon.port_open(HOST, port)


def _served(port: int) -> bool:
    """Whether a server of the home listens beside the hold, and is named when seen from another container."""
    with TemporaryDirectory() as folder:
        (Path(folder) / "net").symlink_to("/proc/net")
        try:
            [server] = local_secret.sockets(HOST, port) or [socket.socket()]
        except OSError:
            return False
        with server:
            server.listen()
            ours = local_secret.refusal(port)
            with patch.object(port_owner, "PROC", Path(folder)):
                return not ours and str(port) in local_secret.refusal(port)


def held() -> bool:
    ports = _two_ports()
    named = {local_secret.VARIABLE: "held", "MCP_PORT": str(ports[0]), local_secret.ROUTER_PORT: str(ports[1])}
    command = [str(tool_deps.command_python() or sys.executable), "-m", "scripts.local_secret", "hold"]
    pipe = subprocess.PIPE
    with (
        patch.dict(os.environ, named),
        subprocess.Popen(command, cwd=ROOT, text=True, stdin=pipe, stdout=pipe, stderr=subprocess.DEVNULL) as holder,
    ):
        started = bool(holder.stdout and holder.stdout.readline())
        kept = started and all(_closed(port) and _served(port) and _closed(port) for port in ports)
        holder.communicate("", timeout=SECONDS)
        return kept and holder.returncode == 0
