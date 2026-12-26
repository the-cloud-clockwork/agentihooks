"""Live check that a stack which brings its own database keeps it against the session's, in its settings and in its
Compose commands, asked of made up stacks. No connection is opened and a stand in takes the place of Docker."""

import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

OWN = "postgresql://own.invalid/ledger"
GENERAL = "postgresql://general.invalid/ledger"
STAND_IN = '#!/bin/sh\nprintf %s "${AGENTIHOOKS_SWARM_DATABASE_URL-gone}"\n'
WITHIN_S = 15


def _used(folder: Path, brought: str) -> tuple[str, str]:
    """The database in the stack's settings, and the session's one as a Compose command of the stack finds it."""
    from scripts.swarm import stack_env, stack_init

    home = folder / "stack"
    home.mkdir(parents=True)
    env_file = home / ".env"
    env_file.write_text(brought and f"AGENTIHOOKS_SWARM_DATABASE_URL={brought}\n")
    docker = folder / "docker"
    docker.write_text(STAND_IN)
    docker.chmod(0o755)
    session = {"AGENTIHOOKS_SWARM_DATABASE_URL": GENERAL}
    chosen = stack_env.settings(env_file, session)["AGENTIHOOKS_SWARM_DATABASE_URL"]
    command = stack_init.compose(home, "up")
    environ = {"PATH": f"{folder}:/usr/bin:/bin", **session}
    found = subprocess.run(command, env=environ, capture_output=True, text=True, check=True, timeout=WITHIN_S)
    return chosen, found.stdout


def kept() -> bool:
    """Whether a stack with its own database keeps it and hides the session's, and one with none takes the session's."""
    with TemporaryDirectory(prefix="stack-own-database-") as folder:
        own = _used(Path(folder) / "own", OWN)
        none = _used(Path(folder) / "none", "")
    return own == (OWN, "gone") and none == (GENERAL, GENERAL)
