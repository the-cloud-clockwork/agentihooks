"""Live check that a mutation statistics part that dies without naming a failing test runs once more and that one that
names a failing test does not, asked of the installed runner over small processes."""

import sys
import time
from contextlib import redirect_stdout
from importlib.util import find_spec
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import Mock

from scripts.feature_checks import loaded_modules
from scripts.feature_checks.mutation_traces_reaching import TEST_ONLY

DIES_ONCE = """
from pathlib import Path
ran = Path("ran")
again = ran.exists()
ran.write_text("")
raise SystemExit(0 if again else 3)
"""
FAILS_A_TEST = """
print("FAILED tests/test_a.py::test_x - assert 1 == 2")
raise SystemExit(1)
"""


def run_again() -> bool:
    held = find_spec("pytest") and find_spec("mutmut")
    missing: dict[str, Any] = {} if held else {name: Mock() for name in TEST_ONLY}
    ends: list[tuple[int | None, bool]] = []
    with loaded_modules.lent(missing):
        from scripts.ci_mutation.runner import run_selection
        from scripts.ci_mutation.stats import SharedStats

        for script in (DIES_ONCE, FAILS_A_TEST):
            with TemporaryDirectory() as name, redirect_stdout(StringIO()):
                work = Path(name)
                stats = SharedStats(work, "head", (0, 2))
                status = run_selection([sys.executable, "-c", script], work, time.monotonic() + 60, stats, False)
                ends.append((status, (work / "run-died.log").exists()))
    return ends == [(0, True), (1, False)]
