"""Live check that the installed build reads the brain feed when a session starts and on none of forty tool calls, and
that the fleet panel's age of the feed still comes from the last good read. One new process, in a home of its own,
which ends after every process it left behind, so nothing writes in that home any more when it is deleted."""

import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
SECONDS = 60
SESSION = """
import atexit
import json
import os
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from hooks import hook_manager
from hooks.connectors.contract import Block, Event
from hooks.context import brain_adapter, project_cache
from scripts.swarm import metrics_fleet
from scripts.swarm_ledger.server_supervisor import reap, subreap

subreap()
atexit.register(reap)
LONG_AGO = 1_000
base = {"session_id": f"brain-feed-read-{uuid.uuid4().hex}", "cwd": str(Path.home())}
arcs = Path.home() / ".agentihooks" / "brain-feed" / "arcs.md"
call = {"tool_name": "Bash", "tool_input": {"command": "echo step"}}


def tell(event, **fields):
    hook_manager.EVENT_HANDLERS[event]({**base, "hook_event_name": event, **fields})


def kept():
    if not project_cache.feed_file().is_file():
        return [], False
    entries = json.loads(project_cache.feed_file().read_text())["entries"]
    return [entry["content"] for entry in entries], metrics_fleet.feed_at_ms() > LONG_AGO * 1000


def start(event: Event) -> list[Block]:
    brain_adapter.inject_on_session_start(event.session, event.cwd)
    return []


with (
    patch("hooks.connectors.discovery.load", return_value=SimpleNamespace(every=0, start=start)),
    patch("scripts.swarm.store.shared_client", return_value=None),
    patch("hooks.lifecycle.deps_kick.kick"),
    patch("hooks.lifecycle.guard.kick"),
    patch("hooks.lifecycle.start_kicks.kick"),
):
    seen = {}
    arcs.parent.mkdir(parents=True)
    arcs.write_text("first")
    tell("SessionStart", source="startup")
    seen["start"] = kept()
    if project_cache.feed_file().is_file():
        os.utime(project_cache.feed_file(), (LONG_AGO, LONG_AGO))
    arcs.write_text("second")
    for number in range(40):
        tell("PreToolUse", **call, tool_use_id=f"call-{number}")
        tell("PostToolUse", **call, tool_use_id=f"call-{number}", tool_response={"stdout": "step", "exitCode": 0})
    seen["calls"] = kept()
    arcs.parent.rename(arcs.parent.with_name("away"))
    tell("SessionStart", source="startup")
    seen["away"] = kept()
    arcs.parent.with_name("away").rename(arcs.parent)
    tell("SessionStart", source="startup")
    seen["again"] = kept()
Path(os.environ["SEEN"]).write_text(json.dumps(seen))
"""
EXPECTED = {
    "start": [["first"], True],
    "calls": [["first"], False],
    "away": [["first"], False],
    "again": [["second"], True],
}


def seen(home: Path) -> dict[str, list[object]]:
    """The kept feed, and whether the panel calls it freshly read, after each step of a session."""
    found = home / "seen.json"
    env = {
        "PATH": os.environ.get("PATH", os.defpath),
        "HOME": str(home),
        "AGENTIHOOKS_TARGET": "claude",
        "AGENTIHOOKS_CONNECTORS": "feed-proof",
        "BRAIN_ENABLED": "true",
        "SEEN": str(found),
    }
    command = [sys.executable, "-c", SESSION]
    subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True, timeout=SECONDS, check=True)
    return json.loads(found.read_text())


def read_at_start_only() -> bool:
    with TemporaryDirectory() as folder:
        return seen(Path(folder)) == EXPECTED
