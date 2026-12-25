"""Live check that the installed protected grader refuses a head that brings back a version announced before the base one
and accepts one announced after it, over a registry held in memory. It runs in a process of its own, so no service that
loads the registered checks loads the grader."""

import json
import subprocess
import sys
from pathlib import Path
from typing import Any
from unittest.mock import patch

SECONDS = 60
GRADER = "scripts/gate_protected.py"


def _refused(announced: list[str], base: str, head: str) -> bool:
    """Whether a head that moves the grader from the base version to its own is refused under the announced versions."""
    from scripts import gate_protected

    grader: Any = gate_protected
    versions = {"base": base, "head": head}

    def blob(_root: Path, rev: str, path: str) -> str:
        return "registry" if path == grader.FROZEN else versions[rev]

    with (
        patch.object(grader, "_blob", side_effect=blob),
        patch.object(grader, "_git", return_value=json.dumps({GRADER: announced})),
    ):
        return bool(grader._frozen_problems(Path(), "base", "base", "head"))


def probe() -> bool:
    """Whether an earlier version and one rolled back by a new announcement stay out, while a later version and the
    rollback itself land."""
    forward, rolled = ["old", "new", "later"], ["old", "weak", "old"]
    return [
        _refused(forward, "new", "old"),
        _refused(forward, "new", "later"),
        _refused(rolled, "old", "weak"),
        _refused(rolled, "weak", "old"),
    ] == [True, False, True, False]


def holds() -> bool:
    """The probe, run in its own process."""
    command = [sys.executable, "-m", "scripts.feature_checks.protected_grader_later_only"]
    root = Path(__file__).resolve().parents[2]
    return subprocess.run(command, cwd=root, capture_output=True, timeout=SECONDS).returncode == 0


if __name__ == "__main__":
    sys.exit(0 if probe() else 1)
