from __future__ import annotations

import asyncio
import os
import signal
import socket
import sys
import time
from contextlib import suppress
from pathlib import Path
from uuid import uuid4

from scripts.feature_checks.mcp_template_resources import ROOT, home, run


async def connect(url: str, root: Path) -> bool:
    from fastmcp import Client
    from fastmcp.client.transports import StreamableHttpTransport

    for _ in range(2):
        transport = StreamableHttpTransport(
            url,
            headers={
                "x-agentihooks-claude-config-dir": str(root),
                "x-agentihooks-agent-session-id": uuid4().hex,
            },
        )
        async with Client(transport, timeout=3) as client:
            if not await client.list_tools():
                return False
    return True


def ended(pid: int, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            reaped, _ = os.waitpid(pid, os.WNOHANG)
        except ChildProcessError:
            return True
        if reaped == pid:
            return True
        time.sleep(0.02)
    return False


def cleanup(pid: int | None, handle: int | None) -> None:
    if handle is None:
        return
    try:
        if pid is not None:
            with suppress(ProcessLookupError):
                signal.pidfd_send_signal(handle, signal.SIGKILL)
            ended(pid, 1)
    finally:
        os.close(handle)


def probe(root: Path) -> bool:
    from collections.abc import Callable
    from typing import Any, cast

    from scripts import install, mcp_daemon

    build_config = cast(Callable[[], dict[str, Any]], getattr(install, "_build_mcp_config"))
    from scripts.targets._common import MCP_SERVER_NAME

    home(root, "package:engineer")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    os.environ.update(
        {
            "AGENTIHOOKS_MCP_SUPERVISOR": "pidfile",
            "MCP_HOST": "127.0.0.1",
            "MCP_PORT": str(port),
            "MCP_TRANSPORT": "http",
            "MCP_CATEGORIES": "doctrine,disclosure",
        }
    )
    pid: int | None = None
    handle: int | None = None
    try:
        first = mcp_daemon.ensure_running("http", sys.executable, str(ROOT), restart=False)
        pid = first.pid
        if pid is not None:
            handle = os.pidfd_open(pid)
        if not first.running or pid is None:
            print(first.detail, file=sys.stderr)
            if mcp_daemon.logfile().is_file():
                print(mcp_daemon.logfile().read_text()[-4000:], file=sys.stderr)
            return False
        registrations = list[str]()
        for _ in range(2):
            os.environ["CLAUDE_CODE_SESSION_ID"] = uuid4().hex
            registrations.append(str(build_config()["mcpServers"][MCP_SERVER_NAME]["url"]))
            reused = mcp_daemon.ensure_running("http", sys.executable, str(ROOT), restart=False)
            if not reused.running or reused.pid != pid:
                return False
        url = f"http://127.0.0.1:{port}/mcp"
        if any(entry != url for entry in registrations) or not asyncio.run(connect(url, root)):
            return False
        if not mcp_daemon.stop():
            return False
        stopped = ended(pid, 2)
        if stopped:
            pid = None
        return stopped
    finally:
        cleanup(pid, handle)


def read() -> bool:
    return run(__name__)


if __name__ == "__main__":
    sys.exit(0 if probe(Path(sys.argv[1])) else 1)
