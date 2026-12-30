from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
from string import Template
from typing import Any
from urllib.parse import parse_qs, urlsplit

from scripts.feature_checks.mcp_template_resources import ROOT, SECONDS, run

FORMATS = ("mcp-json", "claude-desktop", "cursor", "gemini-cli", "goose")
NAME = "agentihooks"
ADDRESS = {"url": "http://localhost:9100/mcp", "headers": {"x-agentihooks-target": "other"}}
COMMAND = {"command": "python", "args": ["-m", "example_mcp", "two words"], "env": {"EXAMPLE_MODE": "two words"}}


def entry(client: str, text: str) -> dict[str, Any]:
    import yaml

    if client == "goose":
        value = yaml.safe_load(text)["extensions"][NAME]
        if value["type"] == "stdio":
            return {"command": value["cmd"], "args": value["args"], "env": value["envs"]}
        assert value["type"] == "streamable_http"
        return {"url": value["uri"], "headers": value["headers"]}
    value = json.loads(text)["mcpServers"][NAME]
    if client == "claude-desktop" and "url" not in value and value != COMMAND:
        args = value["args"]
        assert value["command"] == "npx" and args[:2] == ["-y", "mcp-remote@0.20.0"]
        assert args[3:5] == ["--transport", "http-only"]
        headers = [args[at + 1].split(":", 1) for at, word in enumerate(args) if word == "--header"]
        return {"url": args[2], "headers": {key: Template(val).substitute(value["env"]) for key, val in headers}}
    if client == "gemini-cli" and "httpUrl" in value:
        return {"url": value["httpUrl"], "headers": value["headers"]}
    return {key: val for key, val in value.items() if key != "type"}


def printed(client: str) -> str:
    done = subprocess.run(
        [sys.executable, "-m", "scripts.entry", "mcp", "config", "--format", client],
        cwd=ROOT,
        env={**os.environ, "MCP_HOST": "localhost", "MCP_PORT": "9100"},
        capture_output=True,
        text=True,
        timeout=SECONDS,
        check=True,
    )
    if client == "cursor":
        [link] = [word for word in done.stderr.split() if word.startswith("cursor://")]
        query = parse_qs(urlsplit(link).query)
        assert query["name"] == [NAME]
        linked = json.loads(base64.urlsafe_b64decode(query["config"][0]))
        expected = {"type": "http", **ADDRESS}
        assert {key: linked[key] for key in expected} == expected
        assert set(linked) - set(expected) <= {"transport"}
    return done.stdout


def probe() -> bool:
    from scripts import mcp_config

    address = {"type": "http", "url": ADDRESS["url"], "headers": {"x-example": "two words: value"}}
    try:
        for client in FORMATS:
            assert entry(client, mcp_config.render(client, NAME, address)) == {
                key: value for key, value in address.items() if key != "type"
            }
            assert entry(client, mcp_config.render(client, NAME, COMMAND)) == COMMAND
            assert entry(client, printed(client)) == ADDRESS
    except (AssertionError, KeyError, ValueError, TypeError, OSError, subprocess.SubprocessError):
        return False
    return True


def read() -> bool:
    return run(__name__)


if __name__ == "__main__":
    raise SystemExit(0 if probe() else 1)
