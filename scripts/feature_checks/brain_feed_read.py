"""Live check that the installed build reads the brain feed when a session starts and on none of forty tool calls, and
that the fleet panel's age of the feed still comes from the last good read; and that the start of a session on a hive
prints the feed. Two new processes, each in a home of its own, which end after every process they left behind, so
nothing writes in those homes any more when they are deleted."""

import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts import owned_launches
from scripts.swarm import brain_binding

ROOT = Path(__file__).resolve().parents[2]
SECONDS = 60
SESSION = """
import atexit
import json
import os
import uuid
from pathlib import Path
from unittest.mock import patch

from hooks import hook_manager
from hooks.connectors import brain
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
    if not brain.feed_file().is_file():
        return [], False
    entries = json.loads(brain.feed_file().read_text())["answer"]
    return [entry["content"] for entry in entries], metrics_fleet.feed_at_ms() > LONG_AGO * 1000


with (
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
    if brain.feed_file().is_file():
        os.utime(brain.feed_file(), (LONG_AGO, LONG_AGO))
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


FEED = "the feed of the swarm's brain"
CREDENTIALS = {"SWARM_BRAIN_API_TOKEN": "check-api", "SWARM_BRAIN_MCP_KEY": "check-mcp"}
ORIGINS = {
    "cluster": {"api": "http://api.check-brain.svc:8080", "mcp": "http://mcp.check-brain.svc:8080/mcp"},
    "lan": {"api": "https://api.check-brain.invalid", "mcp": "https://mcp.check-brain.invalid/mcp"},
}
BINDING = {
    "instance": "check-brain",
    "origins": ORIGINS,
    "credentials": {
        "api": {"header": "Authorization", "scheme": "Bearer"},
        "mcp": {"header": "X-API-Key", "scheme": ""},
    },
}
HIVE_SESSION = f"""
import atexit
import uuid
from pathlib import Path
from unittest.mock import patch

from hooks import hook_manager
from scripts.swarm_ledger.server_supervisor import reap, subreap

subreap()
atexit.register(reap)
answer = {{"entries": [{{"id": "check", "title": "Check", "content": {FEED!r}}}]}}
payload = {{"session_id": f"hive-feed-{{uuid.uuid4().hex}}", "cwd": str(Path.home()), "source": "startup"}}
with (
    patch("scripts.swarm.store.shared_client", return_value=None),
    patch("hooks.lifecycle.deps_kick.kick"),
    patch("hooks.lifecycle.guard.kick"),
    patch("hooks.lifecycle.start_kicks.kick"),
    patch("agentibrain.connector.source.get", return_value=answer),
):
    hook_manager.EVENT_HANDLERS["SessionStart"]({{**payload, "hook_event_name": "SessionStart"}})
"""


def _played(home: Path, session: str, **own: str) -> str:
    """What a session with this home prints, in a process that has only the variables named here."""
    env = {
        "PATH": os.environ.get("PATH", os.defpath),
        "HOME": str(home),
        "AGENTIHOOKS_TARGET": "claude",
        "AGENTIHOOKS_CONNECTORS": "brain",
        "AGENTIHOOKS_OWNED_REGISTRY_HOME": str(owned_launches.state_home().resolve()),
        "BRAIN_ENABLED": "true",
        **own,
    }
    command = [sys.executable, "-c", session]
    ended = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True, timeout=SECONDS, check=True)
    return ended.stdout


def seen(home: Path) -> dict[str, list[object]]:
    """The kept feed, and whether the panel calls it freshly read, after each step of a session."""
    found = home / "seen.json"
    _played(home, SESSION, SEEN=str(found))
    return json.loads(found.read_text())


def told_on_a_hive(home: Path) -> int:
    """How often the start of a session bound to its brain inside a cluster tells it the feed, when the session itself
    does not see that it runs in one."""
    operators = home / ".agentihooks" / "swarm" / "brain-binding.json"
    operators.parent.mkdir(parents=True)
    operators.write_text(json.dumps(BINDING))
    operators.chmod(0o600)
    launch = {"HOME": str(home), "KUBERNETES_SERVICE_HOST": "10.0.0.1", **CREDENTIALS}
    bound = brain_binding.resolve(launch)
    session = {brain_binding.VARIABLE: json.dumps(bound), "BRAIN_URL": bound["api"], "BRAIN_HTTP_TOKEN": "check-api"}
    return _played(home, HIVE_SESSION, **CREDENTIALS, **session).count(FEED)


def read_at_start_only() -> bool:
    with TemporaryDirectory() as folder, TemporaryDirectory() as hive:
        return seen(Path(folder)) == EXPECTED and told_on_a_hive(Path(hive)) == 1
