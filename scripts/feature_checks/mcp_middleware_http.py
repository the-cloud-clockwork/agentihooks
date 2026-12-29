import asyncio
import json
import os
import socket
import subprocess
import sys
from contextlib import suppress
from pathlib import Path
from tempfile import TemporaryDirectory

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


async def probe() -> bool:
    from fastmcp import Client

    from hooks import config

    server = build_server()

    @server.tool(output_schema=None)
    def middleware_check_failure(value: str) -> str:
        raise RuntimeError(value)

    port = _port()
    serving = asyncio.create_task(
        server.run_http_async(host=HOST, port=port, transport="http", stateless_http=True, show_banner=False)
    )
    try:
        await _ready(port)
        async with Client(f"http://{HOST}:{port}/mcp", mode="legacy", timeout=15) as client:
            listed = {tool.name for tool in await client.list_tools()}
            if not {"doctrine_reload", FAILURE} <= listed:
                return False
            path = config.AGENTIHOOKS_HOME / "logs" / "mcp.log"
            offset = path.stat().st_size if path.exists() else 0
            answer = await client.call_tool_mcp(FAILURE, {"value": HIDDEN})
        return bool(answer.is_error) and HIDDEN not in answer.model_dump_json() and _recorded(path, offset)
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
