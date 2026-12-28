import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
STUBBED = (
    "tests/test_claude_login.py::test_the_current_terminal_reads_the_process_streams",
    "tests/test_enforcement_cli.py::test_list_wraps_long_messages",
)


@pytest.mark.feature("terminal-size-stub-takes-the-fallback")
@pytest.mark.parametrize("workers", ["0", "2"])
def test_the_reporter_writes_while_the_terminal_size_is_stubbed(tmp_path: Path, workers: str) -> None:
    kept = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("COV_CORE_", "COVERAGE_", "PYTEST_", "CI_"))
    }
    ran = subprocess.run(
        [sys.executable, "-m", "pytest", *STUBBED, "-v", "-n", workers]
        + ["-p", "no:cacheprovider", f"--basetemp={tmp_path / 'nested'}"],
        cwd=ROOT,
        env={**kept, "PYTHONPATH": str(ROOT)},
        capture_output=True,
        text=True,
        timeout=120,
    )
    output = ran.stdout + ran.stderr
    assert ran.returncode == 0, output
    assert re.search(rf"\b{len(STUBBED)} passed\b", output), output
