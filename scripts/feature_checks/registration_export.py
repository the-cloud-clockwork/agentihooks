"""Live check that the entry the installed command prints for other MCP clients works by itself: a second server on a
free port gives its tools to a request made from the printed text alone."""

import json
import subprocess
import sys
import urllib.request

from scripts import mcp_probe, tool_deps
from scripts.feature_checks import server_reload

EXPORT = ("-m", "scripts.entry", "mcp", "export")


def _printed(env: dict[str, str]) -> str:
    done = subprocess.run(
        [str(tool_deps.command_python() or sys.executable), *EXPORT],
        cwd=server_reload.ROOT,
        env={**env, "AGENTIHOOKS_MCP_TRANSPORT": "streamable-http"},
        capture_output=True,
        text=True,
        timeout=server_reload.SECONDS,
    )
    return done.stdout


def _listed(text: str) -> bool:
    entry = json.loads(text)["mcpServers"]["agentihooks"]
    headers = {**mcp_probe.ACCEPT, **entry["headers"]}
    asked = urllib.request.Request(entry["url"], data=mcp_probe.BODY.encode(), headers=headers, method="POST")
    direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with direct.open(asked, timeout=server_reload.SECONDS) as answer:
        return b'"tools"' in answer.read()


def served() -> bool:
    """Whether the printed entry names no variable of the caller and reaches the server it was printed for."""
    with server_reload.serving() as env:
        if env is None:
            return False
        try:
            text = _printed(env)
            return "${" not in text and _listed(text)
        except (OSError, ValueError, KeyError, subprocess.SubprocessError):
            return False
