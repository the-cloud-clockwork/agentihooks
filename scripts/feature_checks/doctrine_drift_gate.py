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


def _checked(folder: Path, section: str, *, document: bool = False) -> tuple[int, list[str]]:
    bundle, state = folder / "bundle", folder / "state"
    (bundle / ".claude").mkdir(parents=True, exist_ok=True)
    state.mkdir(exist_ok=True)
    (bundle / ".claude" / "CLAUDE.md").write_text("## Security\n\nThe floor.\n")
    (bundle / "ci.md").write_text("## 1. First\n\nOne.\n\n## 2. Second\n\nTwo.\n")
    extra = f"  {section}: {{}}\n" if document else f"  ci.2: {{}}\n  {section}: {{digest: The floor holds.}}\n"
    (bundle / "doctrine.yaml").write_text(
        "version: 1\ndocuments:\n  ci: {path: ci.md}\nsections:\n  ci.1: {}\n" + extra
    )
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
    with TemporaryDirectory() as folder:
        root = Path(folder)
        return (
            _checked(root, HELD) == (0, [])
            and _checked(root, GONE) == (1, [GONE])
            and _checked(root, "ci.2", document=True) == (0, [])
            and _checked(root, "ci.1", document=True) == (1, ["ci.2"])
        )
