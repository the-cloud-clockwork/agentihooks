"""Live check that the error that ends a hive drain can be read once the process that drained is gone, asked of the
installed command over a made up hive. Its store is refused before one opens, so no real hive is drained."""

import os
import socket
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

HIVE, SECONDS = "drain-check", 60
NAMED = ("AGENTIHOOKS_HIVE_ID", "SWARM_HIVE_ID")
ROOT = Path(__file__).resolve().parents[2]
REFUSED = "hive drain refused: "


def _run_drain(home: Path) -> tuple[int, str]:
    """The exit code and the error output of a drain that must fail, run to its end in a process of its own."""
    env = {"HOME": str(home), "PATH": os.defpath, "AGENTIHOOKS_HOME": str(home), "AGENTIHOOKS_SWARM_STORE": "refused"}
    command = [sys.executable, "-m", "scripts.entry", "hive", "drain", "--wait", "1"]
    done = subprocess.run(
        command,
        cwd=ROOT,
        env={**env, **dict.fromkeys(NAMED, HIVE)},
        capture_output=True,
        text=True,
        timeout=SECONDS,
    )
    return done.returncode, done.stderr


def holds() -> bool:
    """Whether the ended drain failed as before and left its time, hive, pod, traceback and error in its home."""
    with tempfile.TemporaryDirectory() as folder:
        began = datetime.now(UTC).replace(microsecond=0)
        code, said = _run_drain(Path(folder))
        ended = datetime.now(UTC)
        log = Path(folder) / "logs" / "hive-drain-failures.log"
        lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    if code != 1 or REFUSED not in said or not lines:
        return False
    at, _, told = lines[0].partition(" ")
    return (
        began <= datetime.fromisoformat(at) <= ended
        and told == f"the drain of hive {HIVE} on pod {socket.gethostname()} failed"
        and lines[1] == "Traceback (most recent call last):"
        and any(line.endswith(", in _drain") for line in lines)
        and lines[-1].endswith(f"HiveError: {said.partition(REFUSED)[2].strip()}")
    )
