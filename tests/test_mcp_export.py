import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from scripts import mcp_client
from scripts.profiles import certify

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]

ROOT = Path(__file__).resolve().parents[1]


def _env(home: Path) -> dict[str, str]:
    dropped = ("ALLOWED_TOOLS", "AGENTIHOOKS_MCP_TRANSPORT")
    kept = {name: value for name, value in os.environ.items() if name not in dropped and not name.startswith("MCP_")}
    return kept | {
        "AGENTIHOOKS_HOME": str(home),
        "AGENTIHOOKS_PYTHON": sys.executable,
        "AGENTIHOOKS_SWARM": "demo",
        "PYTHONPATH": str(ROOT),
    }


def _exported(env: dict[str, str]) -> dict[str, Any]:
    command = [sys.executable, "-m", "scripts.entry", "mcp", "export"]
    done = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


@pytest.mark.feature("mcp-registration-export")
async def test_a_client_given_only_the_printed_text_is_served_by_the_real_server(tmp_path: Path) -> None:
    env = _env(tmp_path)
    with certify.serving(env, tmp_path / "server.log") as (port, _pid):
        printed = _exported(env | {"MCP_PORT": str(port)})
        async with mcp_client.connect(printed, timeout=30) as client:
            served = {tool.name for tool in await client.list_tools()}
            [reply] = mcp_client.texts(await client.call_tool_mcp("connector_status", {}))
    assert {"doctrine_reload", "connector_status"} <= served
    assert json.loads(reply)["success"] is True


@pytest.mark.feature("mcp-registration-export")
@pytest.mark.parametrize(
    ("settings", "kind", "url"),
    [
        ({}, "http", "http://localhost:8642/mcp"),
        (
            {"MCP_SCHEME": "https", "MCP_HOST": "tools.example", "MCP_PORT": "9100", "MCP_STREAMABLE_HTTP_PATH": "/x"},
            "http",
            "https://tools.example:9100/x",
        ),
        ({"MCP_TRANSPORT": "sse"}, "http", "http://localhost:8642/mcp"),
    ],
)
def test_the_entry_follows_the_server_settings_and_names_no_caller(
    tmp_path: Path, settings: dict[str, str], kind: str, url: str
) -> None:
    (tmp_path / ".env").write_text("".join(f"{name}={value}\n" for name, value in settings.items()))
    entry = {"type": kind, "url": url, "headers": {"x-agentihooks-target": "other"}}
    assert _exported(_env(tmp_path)) == {"mcpServers": {"agentihooks": entry}}


@pytest.mark.feature("mcp-registration-export")
def test_registered_export_check_proves_http_only(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks import registration_export

    assert registration_export.http_only()
    monkeypatch.setattr(registration_export, "http_only", lambda: False)
    assert registration_export.served() is False


@pytest.mark.feature("mcp-registration-export")
@pytest.mark.parametrize("transport", ["sse", "stdio"])
def test_http_only_check_rejects_legacy_serving(monkeypatch: pytest.MonkeyPatch, transport: str) -> None:
    from scripts.feature_checks import registration_export

    planted = (
        "from hooks.mcp import resolve_transport as original\n"
        "def resolve_transport():\n"
        f"    return {transport!r} if os.environ.get('MCP_TRANSPORT') == {transport!r} else original()\n"
    )
    monkeypatch.setattr(
        registration_export,
        "TRANSPORTS",
        registration_export.TRANSPORTS.replace("from hooks.mcp import resolve_transport", planted),
    )
    assert registration_export.http_only() is False
