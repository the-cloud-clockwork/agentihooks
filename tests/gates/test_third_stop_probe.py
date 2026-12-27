import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytest_plugins = ["tests.gates.test_claim_stop_executor", "tests.gates.test_claim_stop_scheduler_startup"]
BURN = "while True: pass"


@pytest.fixture
def dumps(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "dumps"
    folder.mkdir()
    monkeypatch.setenv("PROBE_DUMPS", str(folder))
    return folder


@pytest.mark.timeout(170)
@pytest.mark.parametrize("burners", [0, 0, 0, 0, 2, 2, 2, 2, 4, 4, 4, 4])
def test_where_the_third_stop_waits(dumps: Path, rig, burners: int) -> None:
    from scripts.gates import lift

    began = time.monotonic()
    marks = []
    busy = [subprocess.Popen([sys.executable, "-S", "-c", BURN]) for _ in range(burners)]
    path = lift.lift_path("stopexec-2026-01-01", "sid-stop", "claim-stop", rig.home / ".agentihooks" / "swarm")

    def stop(name: str) -> None:
        at = time.monotonic()
        done = rig.stop()
        marks.append((name, done.returncode, round(time.monotonic() - at, 2)))

    try:
        for name in ("deny1", "deny2"):
            stop(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"at": time.time()}))
        for name in ("lift1", "lift2", "lift3", "lift4"):
            stop(name)
        path.unlink()
        for name in ("deny3", "deny4", "block"):
            stop(name)
    finally:
        for process in busy:
            process.kill()
    synced = []
    with (rig.home / "sync").open("wb") as handle:
        for _ in range(20):
            at = time.monotonic()
            handle.write(b"x" * 4096)
            handle.flush()
            os.fsync(handle.fileno())
            synced.append(round((time.monotonic() - at) * 1000, 1))
    print("SYNC ms", sorted(synced)[10], max(synced), "load", os.getloadavg(), "cpus", os.cpu_count())
    print("MARKS", burners, round(time.monotonic() - began, 1), marks, rig.ledger_task()["state"])
    for found in sorted(dumps.iterdir()):
        text = found.read_text()
        if text and "scheduler.service" not in found.name:
            print("DUMP", found.name, text[-6000:])
    raise AssertionError("probe")
