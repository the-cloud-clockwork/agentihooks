"""Throwaway: a whole grade with nine workers on Redis and on NATS records."""

import json
import os
import subprocess
import sys
import time
import warnings
from pathlib import Path

import pytest

from tests.events import nats_server

ROOT = Path(__file__).resolve().parents[2]


def _probe(where: str, url: str, folder: Path, units: int) -> dict:
    command = [sys.executable, "-m", "tests.ci_lab.whole_grade_probe", where, url, str(folder), str(units)]
    environ = {name: value for name, value in os.environ.items() if not name.startswith("PYTEST")}
    found = subprocess.run(command, cwd=ROOT, env=environ, capture_output=True, text=True, timeout=800)
    lines = [line for line in found.stdout.splitlines() if line.startswith('{"where"')]
    assert lines, (found.returncode, found.stdout[-3000:], found.stderr[-5000:])
    warnings.warn("WHOLE GRADE | " + lines[0] + " | stderr " + found.stderr[-600:], stacklevel=1)
    return json.loads(lines[0])


@pytest.mark.timeout(900)
@pytest.mark.parametrize("job_s", ["1", "9", "18"])
@pytest.mark.parametrize("where", ["redis", "records"])
def test_a_whole_grade(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str, job_s: str) -> None:
    import redis

    monkeypatch.setenv("PROBE_JOB_S", job_s)

    if where == "records":
        with nats_server.running(tmp_path / "jetstream") as url:
            found = _probe(where, url, tmp_path / "objects", 3_811)
    else:
        port = nats_server.free_port()
        process = subprocess.Popen(
            ["redis-server", "--port", str(port), "--bind", "127.0.0.1", "--dir", str(tmp_path), "--save", ""],
            stdout=subprocess.DEVNULL,
        )
        try:
            for _ in range(200):
                try:
                    redis.Redis(port=port).ping()
                    break
                except redis.ConnectionError:
                    time.sleep(0.05)
            found = _probe(where, f"redis://127.0.0.1:{port}", tmp_path / "objects", 3_811)
        finally:
            process.terminate()
            process.wait(20)
    assert (found["finished twice"], found["failed"]) == (0, [])
