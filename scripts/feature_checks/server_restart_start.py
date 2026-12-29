"""Live check that the installed tool server renews its recorded start time when it restarts itself: a stand-in process
with an old record and a home of its own runs the real self restart and reads its age afterwards."""

import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts import tool_deps

ROOT = Path(__file__).resolve().parents[2]
SECONDS = 60
OWN_SETTINGS = ("AGENTIHOOKS_", "MCP_")
RESTART = """
import json, os
from scripts import mcp_daemon
from scripts.mcp_serving import restart

if record := mcp_daemon.read_pidfile():
    age = mcp_daemon._start_age("pidfile")
    print(record["pid"] == os.getpid() and age is not None and 0 <= age < mcp_daemon.START_LIMIT_SECONDS)
else:
    old = {"pid": os.getpid(), "started_at": "2026-01-01T00:00:00+0000"}
    mcp_daemon.pidfile().write_text(json.dumps(old))
    restart.replace_process()
"""


def renewed() -> bool:
    """Whether a process that restarts itself keeps its number and reads as just started from its record."""
    with TemporaryDirectory() as folder:
        own = {"AGENTIHOOKS_HOME": folder, "HOME": folder}
        done = subprocess.run(
            [str(tool_deps.command_python() or sys.executable), "-c", RESTART],
            cwd=ROOT,
            env={key: value for key, value in os.environ.items() if not key.startswith(OWN_SETTINGS)} | own,
            capture_output=True,
            text=True,
            timeout=SECONDS,
            check=False,
        )
    return done.returncode == 0 and done.stdout.splitlines()[-1:] == ["True"]
