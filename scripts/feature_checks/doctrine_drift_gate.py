"""Live check that the doctrine command, run in a new process over its own state and home, passes a clean bundle folder
and fails the same folder once its sidecar names a section no heading holds."""

import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
SECONDS = 60
HELD = "shared/security"
GONE = "shared/gone"


def _checked(folder: Path, section: str) -> tuple[int, list[str]]:
    """The exit code of the command and the sections it faults, once the sidecar of ``folder`` describes ``section``."""
    bundle, state = folder / "bundle", folder / "state"
    (bundle / ".claude").mkdir(parents=True, exist_ok=True)
    state.mkdir(exist_ok=True)
    (bundle / ".claude" / "CLAUDE.md").write_text("## Security\n\nThe floor.\n")
    (bundle / "doctrine.yaml").write_text(f"version: 1\nsections:\n  {section}: {{digest: The floor holds.}}\n")
    done = subprocess.run(
        [sys.executable, "-m", "scripts.entry", "doctrine", "check", "--bundle", str(bundle), "--json"],
        cwd=ROOT,
        env={"HOME": str(state), "AGENTIHOOKS_HOME": str(state), "PATH": os.defpath},
        capture_output=True,
        text=True,
        timeout=SECONDS,
    )
    found = json.loads(done.stdout or "{}").get("findings", [])
    return done.returncode, [row["where"] for row in found if not row["soft"]]


def read() -> bool:
    """Whether the clean folder passes with no fault and the planted fault is the only one that fails it."""
    with TemporaryDirectory() as folder:
        return _checked(Path(folder), HELD) == (0, []) and _checked(Path(folder), GONE) == (1, [GONE])
