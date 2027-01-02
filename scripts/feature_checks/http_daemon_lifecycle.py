from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from hooks.lifecycle.ledger_servers import terminate
from hooks.proc import find as _process
from scripts.feature_checks.mcp_template_resources import ROOT, home, run

START_SECONDS = 15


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


def answers_late(pid: int) -> bool:
    """Whether a server that outlasted the port wait of the product answers while it lives, until START_SECONDS."""
    from scripts import mcp_daemon

    deadline = time.monotonic() + START_SECONDS
    while time.monotonic() < deadline and mcp_daemon.pid_alive(pid):
        if mcp_daemon.healthy():
            return True
        time.sleep(0.02)
    return False


def cleanup_owned(root: Path, reason: str) -> None:
    records = root / "owned-daemons.jsonl"
    if not records.exists():
        return
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    for line in records.read_text().splitlines():
        try:
            record = json.loads(line)
            pid = int(record["pid"])
            current = _process(pid, Path("/proc"))
            action = "already ended"
            if current is not None and current.state != "Z":
                if record["boot_id"] != boot or current.start_time != record["start_time"]:
                    action = "kept: launch identity differs"
                else:
                    terminate(current, Path("/proc"))
                    ended(pid, 1)
                    current = _process(pid, Path("/proc"))
                    action = "stopped" if current is None or current.state == "Z" else "stop requested"
            print(json.dumps({"pid": pid, "reason": reason, "action": action}), file=sys.stderr)
        except (OSError, ValueError, TypeError, KeyError):
            print(json.dumps({"reason": reason, "action": "kept: unreadable launch record"}), file=sys.stderr)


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
    launch = cast(Callable[..., subprocess.Popen[bytes]], getattr(mcp_daemon, "_spawn_detached"))

    def start(python: str, transport: str, cwd: str) -> subprocess.Popen[bytes]:
        process = launch(python, transport, cwd, start_new_session=False)
        pid = process.pid
        row = _process(pid, Path("/proc"))
        if row is not None:
            owner = _process(os.getpid(), Path("/proc"))
            record = {
                "pid": pid,
                "start_time": row.start_time,
                "boot_id": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
                "owner": [owner.pid, owner.start_time] if owner else None,
            }
            try:
                with (root / "owned-daemons.jsonl").open("a") as output:
                    output.write(json.dumps(record) + "\n")
            except BaseException:
                print(
                    json.dumps({"pid": pid, "reason": "launch record could not be saved", "action": "stop requested"}),
                    file=sys.stderr,
                )
                terminate(row, Path("/proc"))
                raise
        return process

    with patch.object(mcp_daemon, "_spawn_detached", side_effect=start):
        try:
            first = mcp_daemon.ensure_running("http", sys.executable, str(ROOT), restart=False)
            pid = first.pid
            if pid is None or not (first.running or first.starting and answers_late(pid)):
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
            return ended(pid, 2)
        finally:
            cleanup_owned(root, "HTTP lifecycle probe ended")


def read() -> bool:
    return run(__name__, cleanup=cleanup_owned)


if __name__ == "__main__":
    sys.exit(0 if probe(Path(sys.argv[1])) else 1)
