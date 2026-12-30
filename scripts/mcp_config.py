"""agentihooks mcp config: the registration of the shared MCP server in the form another MCP client reads."""

import argparse
import importlib
import json
import sys
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

import yaml

BRIDGE = "mcp-remote@0.20.0"
LOOPBACK = ("localhost", "127.0.0.1", "::1")
GOOSE_SECONDS = 300


def _servers(name: str, entry: dict[str, Any]) -> str:
    return json.dumps({"mcpServers": {name: entry}}, indent=2)


def _bridged(entry: dict[str, Any]) -> dict[str, Any]:
    """The command that carries an address entry for a client that starts commands only.

    A header value travels in env, because some clients break an argument that holds a space.
    """
    if "url" not in entry:
        return entry
    url = str(entry["url"])
    address = urlsplit(url)
    args = ["-y", BRIDGE, url, "--transport", "http-only"]
    if address.scheme == "http" and address.hostname not in LOOPBACK:
        args.append("--allow-http")
    env: dict[str, str] = {}
    for header, value in entry["headers"].items():
        variable = header.upper().replace("-", "_")
        args += ["--header", f"{header}:${{{variable}}}"]
        env[variable] = value
    return {"command": "npx", "args": args, "env": env}


def _claude_desktop(name: str, entry: dict[str, Any]) -> str:
    return _servers(name, _bridged(entry))


def _gemini_cli(name: str, entry: dict[str, Any]) -> str:
    """Older releases of Gemini CLI take url for SSE, so the entry keeps httpUrl, which new ones call deprecated."""
    if "url" not in entry:
        return _servers(name, entry)
    return _servers(name, {"httpUrl": entry["url"], "headers": entry["headers"]})


def _goose(name: str, entry: dict[str, Any]) -> str:
    reached: dict[str, Any]
    if "url" in entry:
        reached = {"type": "streamable_http", "uri": entry["url"], "headers": entry["headers"], "envs": {}}
    else:
        reached = {"type": "stdio", "cmd": entry["command"], "args": entry["args"], "envs": entry["env"]}
    extension: dict[str, Any] = {
        "enabled": True,
        "name": name,
        "description": f"{name} MCP server",
        **reached,
        "env_keys": [],
        "timeout": GOOSE_SECONDS,
    }
    return yaml.safe_dump({"extensions": {name: extension}}, sort_keys=False).rstrip()


RENDERERS: dict[str, Callable[[str, dict[str, Any]], str]] = {
    "mcp-json": _servers,
    "claude-desktop": _claude_desktop,
    "cursor": _servers,
    "gemini-cli": _gemini_cli,
    "goose": _goose,
}


def render(client: str, name: str, entry: dict[str, Any]) -> str:
    """The text one client reads for a server reached by address and headers, or started by command, args and env."""
    return RENDERERS[client](name, entry)


def cursor_link(name: str, entry: dict[str, Any]) -> str:
    """The Cursor install link, from the one FastMCP install target that takes a ready entry."""
    from fastmcp.cli.install.cursor import generate_cursor_deeplink
    from fastmcp.mcp_config import RemoteMCPServer, StdioMCPServer

    server: Any = RemoteMCPServer(**entry, max_sse_event_size=None) if "url" in entry else StdioMCPServer(**entry)
    return generate_cursor_deeplink(name, server)


def main(argv: list[str]) -> int:
    """Print the entry on stdout; the first argument is the action itself."""
    parser = argparse.ArgumentParser(prog="agentihooks mcp config", description=__doc__)
    parser.add_argument("--format", choices=list(RENDERERS), default="mcp-json", help="the client that reads the entry")
    client = parser.parse_args(argv[1:]).format
    install: Any = importlib.import_module("scripts.install")
    servers: dict[str, dict[str, Any]] = install._build_mcp_config("other")["mcpServers"]
    [(name, entry)] = servers.items()
    print(render(client, name, entry))
    if client == "cursor":
        print(f"Install link, not tried in Cursor for an address: {cursor_link(name, entry)}", file=sys.stderr)
    return 0
