import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

import pytest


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
        "from tests.mcp_http_lifecycle_support import capture_sends; "
        "capture_sends(Path(sys.argv[1])); from hooks.mcp import serve; serve()"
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
                "import asyncio, sys; from tests.mcp_http_lifecycle_support import send; asyncio.run(send(sys.argv[1]))",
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
