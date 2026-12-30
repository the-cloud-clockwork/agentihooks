"""Live check that a ledger command starts on its own code: a comment, a get and a tasks command of the installed build,
each a new process with an empty home, load no module of the heavy list before their first request."""

import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
SECONDS = 60
OWN_SETTINGS = ("AGENTIHOOKS_", "LEDGER_", "SWARM_")
SOCKET = "ledger-writer.sock"
HEAVY = (
    "cryptography",
    "importlib.metadata",
    "jsonschema",
    "jwt",
    "nats",
    "psycopg",
    "redis",
    "scripts.inbox.outbox",
    "scripts.inbox.store",
    "scripts.install",
    "scripts.profiles.bundles",
    "scripts.swarm.store",
    "scripts.swarm_ledger.api.routes",
    "scripts.swarm_ledger.api_service",
    "scripts.swarm_ledger.ledger_server",
    "scripts.swarm_v2.runtime.base",
    "scripts.tick.adapters.database_ledger",
    "scripts.tick.ports",
    "scripts.workflows",
    "yaml",
)
COMMANDS = {
    "comment": ("api", "--slug", "sw", "--as", "eng@ab-1", "comment", "tasks/t1", "A light comment"),
    "get": ("ledger", "--slug", "sw", "get", "tasks/t1"),
    "tasks": ("ledger", "--slug", "sw", "tasks", "--state", "claimed"),
}
FIRST_REQUEST = f"""
import json, os, sys

def seen(event, args):
    if event == "socket.connect":
        print(json.dumps([str(args[1]), [name for name in {HEAVY!r} if name in sys.modules]]), flush=True)
        os._exit(0)

sys.addaudithook(seen)
from scripts import entry

sys.argv = ["agentihooks", *sys.argv[1:]]
entry.main()
"""


def fresh(home: Path, code: str, *argv: str) -> str:
    """What ``code`` prints in a new interpreter whose home is ``home`` and whose settings are none of this process."""
    kept = {key: value for key, value in os.environ.items() if not key.startswith(OWN_SETTINGS)}
    done = subprocess.run(
        [sys.executable, "-c", code, *argv],
        cwd=ROOT,
        env={**kept, "HOME": str(home)},
        capture_output=True,
        text=True,
        timeout=SECONDS,
        check=False,
    )
    if done.returncode:
        from hooks.secrets import redact

        stdout = redact(done.stdout, mode="strict")[-2048:]
        stderr = redact(done.stderr, mode="strict")[-2048:]
        raise AssertionError(f"Child interpreter exited with {done.returncode}\nstdout:\n{stdout}\nstderr:\n{stderr}")
    return done.stdout


def first_request(home: Path, command: str) -> tuple[str, list[str]]:
    """The name of the socket the command asks first, and the heavy modules it had loaded by then."""
    address, loaded = json.loads(fresh(home, FIRST_REQUEST, *COMMANDS[command]))
    return Path(address).name, loaded


def light() -> bool:
    """Whether each command reaches this host's ledger writer with no heavy module loaded."""
    with TemporaryDirectory() as folder:
        return all(first_request(Path(folder), command) == (SOCKET, []) for command in COMMANDS)
