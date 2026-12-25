import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WAIT = "import threading\ndef test_hung():\n    threading.Event().wait()\n"
BUSY = "def test_hung():\n    while True:\n        pass\n"
DEATH = "import os\ndef test_hung():\n    os._exit(1)\n"
GUARDED = """import os
import time
def test_hung(monkeypatch):
    def refuse(code):
        raise AssertionError(code)
    monkeypatch.setattr(os, "_exit", refuse)
    time.sleep(6)
"""


def run_in_a_worker(folder: Path, source: str) -> str:
    suite = folder / "test_hung.py"
    suite.write_text(source)
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("CI_LEG_", "PYTEST_", "COV_CORE_", "COVERAGE_"))
    }
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            str(suite),
            "-n",
            "1",
            "--max-worker-restart=0",
            "--timeout=1",
            "--timeout-method=thread",
            "-p",
            "tests.ci_leg_evidence",
            "--tb=short",
        ],
        cwd=ROOT,
        env={**env, "CI_LEG_EVIDENCE": str(folder / "evidence")},
        capture_output=True,
        text=True,
        timeout=20,
    )
    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    timed_out = source != DEATH
    assert ("test_hung ran past its 1 second limit" in output) is timed_out, output
    assert ("crashed while running" in output) is not timed_out, output
    assert "test_hung" in output
    return output


@pytest.mark.wall_clock
@pytest.mark.feature("hung-test-stacks-in-job-log")
@pytest.mark.parametrize("job", ["unit", "unit-selected"])
def test_a_hung_worker_fails_before_the_step_timeout(tmp_path: Path, job: str) -> None:
    import shlex

    import yaml

    workflow = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())
    step_name = "Run tests" if job == "unit" else "Run the selected tests"
    command = next(step["run"] for step in workflow["jobs"][job]["steps"] if step.get("name") == step_name)
    options = shlex.split(command)
    assert "--timeout=60" in options
    assert "--timeout-method=thread" in options
    assert "tests.ci_leg_evidence" in options
    assert not [option for option in options if option.startswith("faulthandler_timeout")]
    output = run_in_a_worker(tmp_path, WAIT)
    assert "Timeout" in output
    assert "threading.py" in output


@pytest.mark.wall_clock
@pytest.mark.feature("hung-test-stacks-in-job-log")
def test_a_busy_test_past_its_limit_shows_its_own_stack(tmp_path: Path) -> None:
    output = run_in_a_worker(tmp_path, BUSY)
    assert "Timeout" in output
    assert "in test_hung" in output


@pytest.mark.wall_clock
@pytest.mark.feature("test-timeout-reported-by-name")
def test_a_test_that_replaced_the_process_exit_still_ends_at_its_limit(tmp_path: Path) -> None:
    assert "in test_hung" in run_in_a_worker(tmp_path, GUARDED)


@pytest.mark.feature("hung-test-stacks-in-job-log")
def test_a_worker_that_dies_by_itself_shows_no_timeout(tmp_path: Path) -> None:
    assert "Timeout" not in run_in_a_worker(tmp_path, DEATH)
