import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from scripts.ci_lab.expand_tests import PYTEST_INVOCATION

ROOT = Path(__file__).resolve().parents[2]
BLOCKED = """import threading
def helper_that_holds():
    threading.Event().wait()
def test_hung():
    threading.Thread(target=helper_that_holds, daemon=True).start()
    threading.Event().wait()
"""
IN_NATIVE_CODE = """import hashlib
def test_hung():
    hashlib.pbkdf2_hmac("sha512", b"a", b"b", 12_000_000)
"""


def _lab_run(folder: Path, source: str) -> tuple[str, float]:
    (folder / "test_planted.py").write_text(source)
    options = ["--timeout=1" if option == "--timeout=60" else option for option in PYTEST_INVOCATION]
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CI_LEG_", "PYTEST_", "COV_CORE_", "COVERAGE_"))}
    started = time.monotonic()
    run = subprocess.run(
        [sys.executable, "-m", *options, "-n", "1", "--max-worker-restart=0", str(folder / "test_planted.py")],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=40,
    )
    output = run.stdout + run.stderr
    print(f"exit {run.returncode} after {time.monotonic() - started:.1f} s\n{output}")
    assert run.returncode == 1, output
    return output, time.monotonic() - started


@pytest.mark.wall_clock
@pytest.mark.feature("lab-names-a-hung-test")
def test_a_blocked_test_is_named_with_the_stack_of_every_thread(tmp_path: Path) -> None:
    output, _ = _lab_run(tmp_path, BLOCKED)
    assert "test_planted.py::test_hung" in output
    assert "Timeout" in output
    assert "in test_hung" in output
    assert "in helper_that_holds" in output


@pytest.mark.wall_clock
@pytest.mark.feature("lab-names-a-hung-test")
def test_a_test_stuck_in_native_code_ends_at_its_limit(tmp_path: Path) -> None:
    output, seconds = _lab_run(tmp_path, IN_NATIVE_CODE)
    assert "test_planted.py::test_hung" in output
    assert "Timeout" in output
    assert seconds < 5
