import fcntl
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.gates.test_claim_stop_executor import (
    test_a_lifted_stop_never_blocks_the_claim_and_clear_restarts_the_streak as lifted_stop,
)

pytest_plugins = ["tests.gates.test_claim_stop_executor"]


@pytest.fixture(autouse=True)
def supervisor_starts_during_readiness_probe(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    from tests.scheduler import process_service

    reader, writer = os.pipe()
    processes: list[subprocess.Popen[Any]] = []
    released: list[bool] = []
    flock = fcntl.flock
    exists = Path.exists

    def release() -> None:
        if not released:
            released.append(True)
            os.write(writer, b"1")

    class LateSupervisor(subprocess.Popen[Any]):
        def __init__(self, argv: Any, **kwargs: Any) -> None:
            if argv[-2:] == ["scripts.scheduler.service", "supervise"]:
                argv = [
                    sys.executable,
                    "-c",
                    "import os, runpy, sys; "
                    f"assert os.read({reader}, 1), 'readiness probe never released supervisor'; "
                    "sys.argv = ['scripts.scheduler.service', 'supervise']; "
                    "runpy.run_module('scripts.scheduler.service', run_name='__main__')",
                ]
                kwargs["pass_fds"] = (reader,)
                processes.append(self)
            super().__init__(argv, **kwargs)

    def held_probe(handle: Any, operation: int) -> None:
        flock(handle, operation)
        if operation == fcntl.LOCK_EX | fcntl.LOCK_NB and not released:
            release()
            processes[0].wait(timeout=10)

    def observe_lock(path: Path) -> bool:
        if path.name == "supervisor.lock":
            release()
        return exists(path)

    monkeypatch.setattr(Path, "exists", observe_lock)
    monkeypatch.setattr(process_service.subprocess, "Popen", LateSupervisor)
    monkeypatch.setattr(fcntl, "flock", held_probe)
    yield
    os.close(writer)
    os.close(reader)


@pytest.mark.parametrize("scope", ["session", "agent", "task"])
def test_lifted_stop_passes_when_supervisor_starts_during_the_readiness_probe(rig, scope):
    lifted_stop(rig, scope)
