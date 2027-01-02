from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.timeout(1800)
def test_twenty_consecutive_whole_file_passes_under_load(tmp_path: Path) -> None:
    evidence = Path(os.environ.get("CI_LEG_EVIDENCE", str(tmp_path)))
    evidence.mkdir(parents=True, exist_ok=True)
    workers = [subprocess.Popen([sys.executable, "-c", "while True: sum(range(10000))"]) for _ in range(2)]
    try:
        for attempt in range(1, 21):
            assert all(worker.poll() is None for worker in workers)
            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "pytest",
                    "tests/lifecycle/test_owned_session_servers.py",
                    "-n0",
                    "--reruns=0",
                    "--timeout=120",
                    "-q",
                ],
                capture_output=True,
                text=True,
                timeout=300,
                check=False,
            )
            heading = f"Whole file pass {attempt}/20 with two live load workers: exit {result.returncode}"
            (evidence / f"owned-session-servers-{attempt:02}.txt").write_text(
                f"{heading}\n{result.args!r}\n{result.stdout}\n{result.stderr}"
            )
            print(heading, flush=True)
            print(result.stdout, flush=True)
            print(result.stderr, flush=True)
            assert result.returncode == 0, (
                f"First failure on whole file pass {attempt}: {result.stdout}\n{result.stderr}"
            )
    finally:
        for worker in workers:
            worker.terminate()
        for worker in workers:
            try:
                worker.wait(timeout=10)
            except subprocess.TimeoutExpired:
                worker.kill()
                worker.wait(timeout=10)
