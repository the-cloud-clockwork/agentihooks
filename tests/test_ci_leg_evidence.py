import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest


@pytest.mark.feature("queue-leg-live-evidence")
@pytest.mark.parametrize("workers", ["0", "2"])
def test_deadline_captures_every_pytest_process_before_kill(tmp_path: Path, workers: str) -> None:
    root = Path(__file__).resolve().parents[1]
    (tmp_path / "test_wait.py").write_text("import time\ndef test_wait():\n    time.sleep(90)\n")
    env = {key: value for key, value in os.environ.items() if not key.startswith(("COV_CORE_", "COVERAGE_", "PYTEST_"))}
    env.update(PYTHONPATH=str(root), CI_LEG_CAPTURE_SECONDS="3", CI_LEG_EVIDENCE=str(tmp_path / "evidence"))
    process = subprocess.Popen(
        [sys.executable, "-m", "pytest", "-q", "-p", "scripts.ci_leg_evidence", "-n", workers, "test_wait.py"],
        cwd=tmp_path,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    expected = 1 if workers == "0" else 3
    stacks: list[Path] = []
    try:
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            stacks = list((tmp_path / "evidence").glob("stacks-*.txt"))
            if len(stacks) == expected and all(
                "Thread" in path.read_text() or "thread" in path.read_text() for path in stacks
            ):
                break
            time.sleep(0.05)
        assert len(stacks) == expected
        assert process.poll() is None
    finally:
        os.killpg(process.pid, signal.SIGKILL)
        process.wait(timeout=10)
    snapshots = [json.loads(path.read_text()) for path in (tmp_path / "evidence").glob("snapshot-*.json")]
    assert len(snapshots) == expected
    assert {row["role"] for row in snapshots} == ({"controller"} if workers == "0" else {"controller", "gw0", "gw1"})
    assert len({row["deadline"] for row in snapshots}) == 1
    assert all(row["elapsed"] >= 0 and "cpu.stat" in row["cgroup"] for row in snapshots)
