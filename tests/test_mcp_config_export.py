import base64
import json
import os
import subprocess
import sys
from pathlib import Path
from string import Template
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
import yaml

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]

ROOT = Path(__file__).resolve().parents[1]
FORMATS = ("mcp-json", "claude-desktop", "cursor", "gemini-cli", "goose")
NAME = "agentihooks"
ADDRESS = {
    "type": "http",
    "url": "http://localhost:8642/mcp",
    "headers": {"x-agentihooks-target": "other", "Authorization": "Bearer a b: c"},
}
COMMAND = {"command": "/opt/my tools/run", "args": ["--name", "a b", "yes", 'q"x'], "env": {"KEY": "1", "TEXT": "é: #"}}


def _rendered(client: str, entry: dict[str, Any]) -> str:
    from scripts import mcp_config

    return mcp_config.render(client, NAME, entry)


def _unbridged(entry: dict[str, Any]) -> dict[str, Any]:
    package, url, *options = entry["args"][1:]
    assert (entry["command"], entry["args"][0], package.split("@")[0]) == ("npx", "-y", "mcp-remote")
    assert options[:2] == ["--transport", "http-only"]
    pairs = [options[at + 1].split(":", 1) for at, word in enumerate(options) if word == "--header"]
    assert not any(" " in word for word in entry["args"])
    return {"url": url, "headers": {name: Template(value).substitute(entry["env"]) for name, value in pairs}}


def _read(client: str, text: str) -> dict[str, Any]:
    """The entry the client itself would take from the printed text."""
    if client == "goose":
        entry = yaml.safe_load(text)["extensions"][NAME]
        assert (entry["name"], entry["enabled"]) == (NAME, True)
        if entry["type"] == "stdio":
            return {"command": entry["cmd"], "args": entry["args"], "env": entry["envs"]}
        assert entry["type"] == "streamable_http"
        return {"url": entry["uri"], "headers": entry["headers"]}
    entry = json.loads(text)["mcpServers"][NAME]
    if client == "claude-desktop" and "mcp-remote" in " ".join(entry["args"]):
        return _unbridged(entry)
    if client == "gemini-cli" and "httpUrl" in entry:
        return {"url": entry["httpUrl"], "headers": entry["headers"]}
    return {key: value for key, value in entry.items() if key != "type"}


def _linked(link: str) -> dict[str, Any]:
    asked = urlsplit(link)
    fields = parse_qs(asked.query)
    assert (asked.scheme, asked.netloc, fields["name"]) == ("cursor", "anysphere.cursor-deeplink", [NAME])
    return json.loads(base64.urlsafe_b64decode(fields["config"][0]))


@pytest.mark.feature("mcp-config-client-formats")
@pytest.mark.parametrize("client", FORMATS)
def test_the_address_and_headers_come_back_from_each_format(client: str) -> None:
    assert _read(client, _rendered(client, ADDRESS)) == {"url": ADDRESS["url"], "headers": ADDRESS["headers"]}


@pytest.mark.feature("mcp-config-client-formats")
@pytest.mark.parametrize("client", FORMATS)
def test_the_command_args_and_env_come_back_from_each_format(client: str) -> None:
    assert _read(client, _rendered(client, COMMAND)) == COMMAND


@pytest.mark.feature("mcp-config-client-formats")
@pytest.mark.parametrize("entry", [ADDRESS, COMMAND])
def test_the_cursor_link_carries_the_whole_entry(entry: dict[str, Any]) -> None:
    from scripts import mcp_config

    linked = _linked(mcp_config.cursor_link(NAME, entry))
    assert {key: linked[key] for key in entry} == entry
    assert set(linked) - set(entry) <= {"transport"}


@pytest.mark.feature("mcp-config-client-formats")
@pytest.mark.parametrize(
    ("url", "allowed"),
    [
        ("http://localhost:8642/mcp", False),
        ("http://127.0.0.1:8642/mcp", False),
        ("http://[::1]:8642/mcp", False),
        ("https://tools.example/mcp", False),
        ("http://tools.example/mcp", True),
    ],
)
def test_the_bridge_allows_plain_http_only_off_this_machine(url: str, allowed: bool) -> None:
    entry = json.loads(_rendered("claude-desktop", ADDRESS | {"url": url}))["mcpServers"][NAME]
    assert ("--allow-http" in entry["args"]) is allowed


@pytest.mark.feature("mcp-config-client-formats")
@pytest.mark.parametrize("client", FORMATS)
def test_the_command_prints_the_registration_of_the_shared_server(tmp_path: Path, client: str) -> None:
    dropped = ("ALLOWED_TOOLS", "AGENTIHOOKS_MCP_TRANSPORT")
    kept = {name: value for name, value in os.environ.items() if name not in dropped and not name.startswith("MCP_")}
    env = kept | {"AGENTIHOOKS_HOME": str(tmp_path), "MCP_PORT": "9100", "PYTHONPATH": str(ROOT)}
    done = subprocess.run(
        [sys.executable, "-m", "scripts.entry", "mcp", "config", "--format", client],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0, done.stderr
    served = {"url": "http://localhost:9100/mcp", "headers": {"x-agentihooks-target": "other"}}
    assert _read(client, done.stdout) == served
    links = [word for word in done.stderr.split() if word.startswith("cursor://")]
    assert [_linked(link)["url"] for link in links] == ([served["url"]] if client == "cursor" else [])
