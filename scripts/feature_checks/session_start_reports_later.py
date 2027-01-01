"""Live check that a session start of the installed build returns before its hive join report and its fix receipt end,
played in a child with a throwaway home against a message server that takes connections and never speaks."""

import json
import os
import socket
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
WAIT_S = 30.0
CHILD = "from scripts.feature_checks import session_start_reports_later as check; check.start()"
ENDS = ["hive join report failed", "fresh session receipt failed"]
NEIGHBOURS = (
    "_herdr_resume",
    "_quick_root_cron_start",
    "_register_broadcast_session",
    "_request_trace_flush",
    "_run_start_conditions",
    "_start_documentation_session",
    "_swarm_ledger",
)
KICKS = ("hooks.lifecycle.guard.session_event", "hooks.lifecycle.deps_kick.kick", "hooks.lifecycle.start_kicks.kick")


def ended(home: Path) -> list[tuple[str, str]]:
    """The reports the hook log names as ended without an answer, in order, each with its error."""
    try:
        lines = (home / "logs" / "hooks.log").read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []
    rows = [json.loads(line) for line in lines]
    return [(row["message"], row["payload"]["error"]) for row in rows if row["message"] in ENDS]


def start() -> None:
    """Play one session start without the steps beside the reports, and exit with how many reports ended before it returned."""
    from hooks import hook_manager

    for name in NEIGHBOURS:
        patch.object(hook_manager, name).start()
    for name in (*KICKS, "hooks.hook_manager.connectors.start"):
        patch(name).start()
    payload = {
        "hook_event_name": "SessionStart",
        "session_id": "reports-later",
        "source": "startup",
        "cwd": os.getcwd(),
    }
    hook_manager.on_session_start(payload)
    raise SystemExit(len(ended(Path(os.environ["AGENTIHOOKS_HOME"]))))


def running(folder: Path) -> bool:
    """Whether a process still works in this folder, as the child and everything it started do."""
    for place in Path("/proc").glob("[0-9]*/cwd"):
        try:
            if place.readlink() == folder:
                return True
        except OSError:
            continue
    return False


def within(limit_s: float, met: Callable[[], bool]) -> bool:
    until = time.monotonic() + limit_s
    while not met():
        if time.monotonic() > until:
            return False
        time.sleep(0.05)
    return True


def returns_first() -> bool:
    """Whether the start returns while the store holds both reports, a later process then logs both in order as cut off,
    and that process ends."""
    from scripts.swarm.lab_start_check import CannotTell

    if not Path("/proc/self/cwd").exists():
        raise CannotTell("cannot tell, this machine has no process folder to see the reports' process end")
    with TemporaryDirectory() as name, socket.create_server(("127.0.0.1", 0)) as silent:
        folder = Path(name).resolve()
        home = folder / ".agentihooks"
        env = {
            "PATH": os.environ.get("PATH", os.defpath),
            "PYTHONPATH": str(ROOT),
            "HOME": str(folder),
            "AGENTIHOOKS_HOME": str(home),
            "AGENTIHOOKS_OWNED_REGISTRY_HOME": str(home),
            "AGENTIHOOKS_TARGET": "claude",
            "AGENTIHOOKS_SWARM": "probe",
            "AGENTIHOOKS_AGENT_NAME": "probe",
            "AGENTIHOOKS_HIVE_ID": "probe",
            "AGENTIHOOKS_BUS": "nats",
            "AGENTIHOOKS_BUS_URL": f"nats://127.0.0.1:{silent.getsockname()[1]}",
            "AGENTIHOOKS_SWARM_STORE": "records",
        }
        command = [sys.executable, "-c", CHILD]
        try:
            child = subprocess.run(command, cwd=folder, env=env, capture_output=True, timeout=WAIT_S, check=False)
            silent.settimeout(WAIT_S)
            silent.accept()[0].close()
        except (OSError, subprocess.SubprocessError):
            return False
        finally:
            silent.close()
            over = within(WAIT_S, lambda: not running(folder))
        return child.returncode == 0 and over and ended(home) == [(end, "Unreachable") for end in ENDS]
