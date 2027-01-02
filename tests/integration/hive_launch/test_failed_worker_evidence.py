"""A failed hive launch smoke prints the log and the health answers of its worker before the cleanup."""

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
NATS = "mirror.gcr.io/library/nats:2.15.4-alpine"
PLANT = "local/agentihooks-hive-proof-unhealthy"
DOCKERFILE = f"""FROM {NATS}
ENTRYPOINT []
COPY --chmod=755 python /usr/local/bin/python
"""
WORKER = """#!/bin/sh
if [ "$2" = ready ]; then echo 'planted probe answer'; exit 1; fi
echo 'planted worker log'
exec sleep 600
"""


def run(*args: str, timeout: int = 120, **env: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args, cwd=ROOT, env={**os.environ, **env}, capture_output=True, text=True, timeout=timeout, check=False
    )


@pytest.mark.docker
@pytest.mark.timeout(420)
def test_an_unhealthy_worker_leaves_its_log_and_health_answers(tmp_path: Path) -> None:
    (tmp_path / "Dockerfile").write_text(DOCKERFILE)
    (tmp_path / "python").write_text(WORKER)
    pulled = run("bash", "scripts/packaging/pull-runtime-image.sh", NATS)
    assert pulled.returncode == 0, pulled.stderr
    built = run("docker", "build", "-t", PLANT, str(tmp_path))
    assert built.returncode == 0, built.stderr

    smoke = run("bash", "scripts/packaging/hive-launch-smoke.sh", timeout=240, SWARM_SMOKE_IMAGE=PLANT)

    print(smoke.stdout, smoke.stderr, sep="\n")
    assert smoke.returncode == 1
    assert "is unhealthy" in smoke.stderr
    assert "Worker health answers:\n" in smoke.stderr
    evidence, removal = smoke.stderr.split("Worker log:\n", 1)[1].split("Stopping", 1)
    log, answers = evidence.split("Worker health answers:\n", 1)
    assert "planted worker log" in log
    assert answers.count("exit 1: planted probe answer") == 5
    assert "Removed" in removal
    left = run("docker", "ps", "-aq", "--filter", f"ancestor={PLANT}")
    assert left.returncode == 0 and not left.stdout.strip()
