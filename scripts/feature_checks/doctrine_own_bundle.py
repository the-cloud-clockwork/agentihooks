"""Live check that the doctrine command passes a bundle with no entry for the packaged CI manifesto, and refuses the
same bundle once it describes a section that manifesto does not hold."""

import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
SECONDS = 60
CLEAN = "shared/security"
STALE = "ci.99"


def _checked(folder: Path, section: str) -> tuple[int, list[str], int]:
    """The exit code, the places of the faults and the count of coverage notes for a bundle with this one entry."""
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
    notes = [row for row in found if row["soft"] and row["kind"] == "coverage" and row["where"].startswith("ci.")]
    return done.returncode, [row["where"] for row in found if not row["soft"]], len(notes)


def read() -> bool:
    with TemporaryDirectory() as folder:
        code, faults, notes = _checked(Path(folder), CLEAN)
        stale_code, stale_faults, _ = _checked(Path(folder), STALE)
        return (code, faults) == (0, []) and notes > 0 and stale_code == 1 and STALE in stale_faults
