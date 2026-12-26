"""Live check that the installed launcher starts a proof swarm's session on the store the proof names while the env
files name another one, that a normal swarm's session still takes the env files, and that a proof naming no store is
refused. It opens no store: it reads the settings a session ends with, on a throwaway home with made up addresses."""

import json
import os
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

SECONDS = 60
ROOT = Path(__file__).resolve().parents[2]
PROOF, NORMAL = "proof-000000-probe-1", "probe-swarm"
OWN, LIVE = "nats://127.0.0.1:1", "nats://127.0.0.1:2"
URL, STORE = "AGENTIHOOKS_BUS_URL", "AGENTIHOOKS_SWARM_STORE"
CREDENTIALS = "AGENTIHOOKS_BUS_CREDENTIALS"
FILES = f"AGENTIHOOKS_BUS=nats\n{URL}={LIVE}\n{CREDENTIALS}=/probe/live.creds\n"
SHOW = (
    "from scripts import install; install._load_claude_runtime_env(); import hooks.config, json, os; "
    "print(json.dumps(dict(os.environ)))"
)


def machine(folder: Path, files: str) -> dict[str, str]:
    """The environment of a throwaway computer whose env file holds ``files``."""
    state = folder / ".agentihooks"
    state.mkdir()
    (state / ".env").write_text(files)
    return {"HOME": str(folder), "AGENTIHOOKS_HOME": str(state), "PATH": os.environ.get("PATH", "")}


def session(machine: dict[str, str], swarm: str, named: dict[str, str]) -> dict[str, Any]:
    """The settings a session of the swarm ends with, from the launcher's fill to the hooks' own env loader."""
    from scripts import init_agent, operator_env

    launcher: Any = init_agent
    environ = {**machine, **named, "AGENTIHOOKS_SWARM": swarm, init_agent.SPAWN: "1"}
    operator_env.fill(environ)
    launched = launcher._launch_environ(environ, "probe", False)
    script = operator_env.source_line(launched) + launcher._swarm_exports(launched)
    command = ["bash", "-c", script + shlex.join([sys.executable, "-c", SHOW])]
    done = subprocess.run(command, env=machine, cwd=ROOT, capture_output=True, text=True, timeout=SECONDS, check=True)
    return json.loads(done.stdout.splitlines()[-1])


def _refused(machine: dict[str, str]) -> bool:
    try:
        session(machine, PROOF, {})
    except ValueError as reason:
        return URL in str(reason) and LIVE not in str(reason)
    return False


def holds() -> bool:
    """Whether the proof keeps its own store, the normal swarm the env files' one and the unnamed proof is refused."""
    with tempfile.TemporaryDirectory(prefix="proof-own-store-") as folder:
        own = {"AGENTIHOOKS_BUS": "nats", URL: OWN, "LEDGER_DIR": f"{folder}/own-ledger"}
        computer = machine(Path(folder), FILES)
        proof, normal = session(computer, PROOF, own), session(computer, NORMAL, own)
        kept = (proof.get(URL), proof.get(STORE), proof.get(CREDENTIALS)) == (OWN, "records", "")
        return kept and normal.get(URL) == LIVE and STORE not in normal and _refused(computer)
