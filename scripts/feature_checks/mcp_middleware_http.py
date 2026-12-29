import asyncio
import json
import os
import socket
import subprocess
import sys
from contextlib import suppress
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from hooks.mcp import build_server
from scripts import tool_deps

ROOT = Path(__file__).resolve().parents[2]
HOST = "127.0.0.1"
SECONDS = 60
HIDDEN = "mcp-middleware-private-detail"
FAILURE = "middleware_check_failure"


def _port() -> int:
    with socket.socket() as connection:
        connection.bind((HOST, 0))
        return int(connection.getsockname()[1])


async def _ready(port: int) -> None:
    for _ in range(300):
        try:
            _, writer = await asyncio.open_connection(HOST, port)
        except OSError:
            await asyncio.sleep(0.05)
        else:
            writer.close()
            await writer.wait_closed()
            return
    raise TimeoutError("middleware check server did not start")


def _recorded(path: Path, offset: int) -> bool:
    if not path.exists():
        return False
    with path.open(encoding="utf-8") as stream:
        stream.seek(offset)
        text = stream.read()
    return HIDDEN not in text and any(
        row.get("message") == "MCP request failed"
        and row.get("payload", {}).get("method") == "tools/call"
        and row.get("payload", {}).get("component") == FAILURE
        for row in (json.loads(line) for line in text.splitlines())
    )


def _ask(port: int, method: str, params: dict[str, Any]) -> dict[str, Any]:
    client = HTTPConnection(HOST, port, timeout=15)
    try:
        client.request(
            "POST",
            "/mcp",
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}),
            {
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
                "MCP-Protocol-Version": "2025-06-18",
            },
        )
        body = client.getresponse().read().decode("utf-8")
    finally:
        client.close()
    line = next(line for line in body.splitlines() if line.startswith(("{", "data: {")))
    return json.loads(line.removeprefix("data: "))["result"]


async def probe() -> bool:
    from hooks import config

    server = build_server()

    def middleware_check_failure(value: str) -> str:
        raise RuntimeError(value)

    server.tool(name=FAILURE, output_schema=None)(middleware_check_failure)
    port = _port()
    serving = asyncio.create_task(
        server.run_http_async(host=HOST, port=port, transport="http", stateless_http=True, show_banner=False)
    )
    try:
        await _ready(port)
        listed = await asyncio.to_thread(_ask, port, "tools/list", {})
        if not {"doctrine_reload", FAILURE} <= {tool["name"] for tool in listed["tools"]}:
            return False
        path = config.AGENTIHOOKS_HOME / "logs" / "mcp.log"
        offset = path.stat().st_size if path.exists() else 0
        answer = await asyncio.to_thread(_ask, port, "tools/call", {"name": FAILURE, "arguments": {"value": HIDDEN}})
        return bool(answer.get("isError")) and HIDDEN not in json.dumps(answer) and _recorded(path, offset)
    finally:
        serving.cancel()
        with suppress(asyncio.CancelledError):
            await serving


def read() -> bool:
    with TemporaryDirectory() as folder:
        done = subprocess.run(
            [
                str(tool_deps.command_python() or sys.executable),
                "-m",
                "scripts.feature_checks.mcp_middleware_http",
                "--probe",
            ],
            cwd=ROOT,
            env={"HOME": folder, "AGENTIHOOKS_HOME": folder, "PATH": os.defpath, "AGENTIHOOKS_MCP_LOG": "1"},
            capture_output=True,
            timeout=SECONDS,
        )
    return done.returncode == 0


if __name__ == "__main__":
    passed = asyncio.run(probe()) if sys.argv[1:] == ["--probe"] else read()
    raise SystemExit(0 if passed else 1)
