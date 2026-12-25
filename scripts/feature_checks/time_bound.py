"""Live check that a unit leg names and fails a test close to its own time limit, asked of the installed script over
records made up for it."""

import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "ci_test_time_bound.py"
SECONDS = 30


def _graded(took: float) -> tuple[int, str]:
    """The exit code and the output of the installed script for one test that took ``took`` of its 60 seconds."""
    with TemporaryDirectory() as folder:
        records = Path(folder, "cpu.jsonl")
        records.write_text(json.dumps({"nodeid": "t.py::test_slow", "seconds": took, "limit": 60.0}) + "\n")
        command = [sys.executable, str(SCRIPT), str(records)]
        done = subprocess.run(command, capture_output=True, text=True, timeout=SECONDS)
    return done.returncode, done.stdout


def named() -> bool:
    """Whether a test of 55 of its 60 seconds is named and fails the leg, while one of 30 seconds passes in silence."""
    code, output = _graded(55.0)
    return code == 1 and "t.py::test_slow took 55.0 of its 60 seconds" in output and _graded(30.0) == (0, "")
