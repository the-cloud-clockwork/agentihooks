import asyncio
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any
from urllib.error import URLError
from urllib.request import urlopen

import pytest


def _capture_sends(path: Path) -> None:
    from scripts.inbox import channel_send, cli, outbox
    from scripts.inbox.store import InboxStore, Item
    from tests.store_double import StoreDouble

    store = InboxStore(StoreDouble())
    cli.connected = lambda operation: store
    channel_send.receivers = lambda channel, skipped: (("http-proof-recipient",), ())
    original = outbox.post

    def post(store: Any, message: outbox.Post) -> Item | None:
        item = original(store, message)
        assert item is not None
        with path.open("a") as output:
            output.write(json.dumps({"sender": item.sender, "text": item.text}) + "\n")
        return item

    outbox.post = post


async def _send(url: str) -> None:
    from fastmcp import Client
    from fastmcp.client.transports import StreamableHttpTransport

    from scripts import mcp_client

    async def send(name: str) -> None:
        headers = {"X-Agentihooks-Agent": name, "x-agentihooks-target": "claude"}
        async with Client(StreamableHttpTransport(url, headers=headers)) as client:
            result = await client.call_tool_mcp(
                "channel_publish", {"channel": "http-proof", "message": name, "ttl_seconds": 0}
            )
            assert json.loads(mcp_client.texts(result)[0])["success"]

    await asyncio.gather(*(send(name) for name in ("first-claude-agent", "second-claude-agent")))


def _wait_for_health(server: subprocess.Popen[bytes], url: str, log: Path) -> None:
    deadline = time.monotonic() + 60
    while True:
        try:
            with urlopen(url + "/healthz", timeout=1) as response:
                assert response.status == 200
                return
        except (OSError, URLError):
            assert server.poll() is None and time.monotonic() < deadline, log.read_text()
            time.sleep(0.05)


@pytest.mark.feature("mcp-http-daemon-lifecycle")
def test_two_claude_sessions_send_messages_as_their_own_agents(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[1]
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    env = {name: value for name, value in os.environ.items() if name not in ("ALLOWED_TOOLS", "MCP_CATEGORIES")}
    env |= {
        "MCP_TRANSPORT": "http",
        "MCP_HOST": "127.0.0.1",
        "MCP_PORT": str(port),
        "MCP_CATEGORIES": "channels",
        "AGENTIHOOKS_HOME": str(tmp_path / "state"),
        "CLAUDE_CONFIG_DIR": str(tmp_path / "claude"),
    }
    startup = (
        "import sys; from pathlib import Path; "
        "from tests.test_mcp_http_lifecycle import _capture_sends; "
        "_capture_sends(Path(sys.argv[1])); from hooks.mcp import serve; serve()"
    )
    capture = tmp_path / "sends.jsonl"
    log = tmp_path / "server.log"
    url = f"http://127.0.0.1:{port}"
    with log.open("wb") as output:
        server = subprocess.Popen(
            [sys.executable, "-c", startup, str(capture)], cwd=root, env=env, stdout=output, stderr=output
        )
    try:
        _wait_for_health(server, url, log)
        client = subprocess.run(
            [
                sys.executable,
                "-c",
                "import asyncio, sys; from tests.test_mcp_http_lifecycle import _send; asyncio.run(_send(sys.argv[1]))",
                url + "/mcp",
            ],
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        assert client.returncode == 0, client.stderr
        rows = [json.loads(row) for row in capture.read_text().splitlines()]
        names = ("first-claude-agent", "second-claude-agent")
        assert {(row["sender"], row["text"]) for row in rows} == {(name, name) for name in names}
    finally:
        server.terminate()
        server.wait(timeout=15)
