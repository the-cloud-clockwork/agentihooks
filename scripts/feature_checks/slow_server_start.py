"""Live check that the installed build waits for a tool server that answers late: a second session start keeps its
process, and init and the start and restart commands end well. The server is a slow stand-in on a free port with a
home of its own."""

import os
import socket
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts import owned_launches, tool_deps

ROOT = Path(__file__).resolve().parents[2]
SECONDS = 60
HOST = "127.0.0.1"
OWN_SETTINGS = ("AGENTIHOOKS_", "MCP_")
SLOW_SERVER = """
import http.server, os, time

time.sleep(3)


class Health(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()


http.server.HTTPServer((os.environ["MCP_HOST"], int(os.environ["MCP_PORT"])), Health).serve_forever()
"""
STARTS = """
import sys
from pathlib import Path
from scripts import install, mcp_daemon

mcp_daemon.PORT_WAIT_SECONDS = 1
install.AGENTIHOOKS_ROOT = Path(sys.argv[1])
install._resolve_server_python = lambda: Path(sys.executable)


def session_start():
    mcp_daemon.ensure_running("http", sys.executable, sys.argv[1], restart=False)
    return mcp_daemon.read_pidfile().get("pid")


try:
    first = session_start()
    kept = first is not None and session_start() == first
    mcp_daemon.stop()
    ended = [mcp_daemon.main(action, sys.executable, sys.argv[1]) for action in ("start", "restart")]
    mcp_daemon.stop()
    install._ensure_mcp_daemon("http")
    print(kept and ended == [0, 0] and mcp_daemon.healthy())
finally:
    mcp_daemon.stop()
"""


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind((HOST, 0))
        return probe.getsockname()[1]


def waited() -> bool:
    """Whether two session starts beside a slow server leave one process, and both commands and init end well."""
    with TemporaryDirectory() as folder:
        hooks = Path(folder) / "checkout" / "hooks"
        hooks.mkdir(parents=True)
        (hooks / "__init__.py").touch()
        (hooks / "mcp.py").write_text(SLOW_SERVER)
        own = {
            "AGENTIHOOKS_HOME": str(Path(folder) / "state"),
            "AGENTIHOOKS_MCP_SUPERVISOR": "pidfile",
            "AGENTIHOOKS_OWNED_REGISTRY_HOME": str(owned_launches.state_home().resolve()),
            "HOME": folder,
            "MCP_HOST": HOST,
            "MCP_PORT": str(_free_port()),
        }
        done = subprocess.run(
            [str(tool_deps.command_python() or sys.executable), "-c", STARTS, str(hooks.parent)],
            cwd=ROOT,
            env={key: value for key, value in os.environ.items() if not key.startswith(OWN_SETTINGS)} | own,
            capture_output=True,
            text=True,
            timeout=SECONDS,
            check=False,
        )
    return done.returncode == 0 and done.stdout.splitlines()[-1:] == ["True"]
