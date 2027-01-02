"""The tick starts its detached host jobs without waiting for their process to start."""

from collections.abc import Callable
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.instruction_register import note_index_job
from scripts.ledger_knowledge import warm_job
from scripts.swarm import refresh_job, snapshot_job
from scripts.swarm.store import RedisStore
from scripts.tick import pool
from scripts.tick.adapters.host import local_host
from scripts.tick.deadline import Deadline
from tests.store_double import StoreDouble

KNOWLEDGE_WARM_JOB = REFRESH_SPAWN = SNAPSHOT_SPAWN = True
JOBS = ["note index", "knowledge", "refresh", "snapshot"]


def _start(job: str, home: Path, monkeypatch: pytest.MonkeyPatch, popen: Callable[..., Any]) -> None:
    for module in (note_index_job, warm_job, refresh_job, snapshot_job):
        monkeypatch.setattr(module, "subprocess", SimpleNamespace(Popen=popen, DEVNULL=-3))
    monkeypatch.setattr(snapshot_job.snapshot, "due", lambda *args: True)
    monkeypatch.setattr(snapshot_job.snapshot, "path", lambda slug: home / f"{slug}.json")
    host = local_host(RedisStore(StoreDouble()), "sw", {"AGENTIHOOKS_HOME": str(home)})
    host.run({"job": job, "now_ms": 1}, deadline=Deadline.after(5))


@pytest.mark.feature("tick-job-starts-handed-over")
@pytest.mark.parametrize("mode", [pool.SEQUENTIAL, pool.PARALLEL])
@pytest.mark.parametrize("job", JOBS)
def test_a_slow_process_start_never_holds_the_step(
    job: str, mode: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    returned = Event()
    order: list[str] = []

    def popen(*args: Any, **kwargs: Any) -> None:
        returned.wait(10)
        order.append("process started")

    with pool.running(mode):
        _start(job, tmp_path, monkeypatch, popen)
        order.append("step ended")
        returned.set()
    assert order == ["step ended", "process started"]


@pytest.mark.feature("tick-job-starts-handed-over")
@pytest.mark.parametrize("job", JOBS)
def test_outside_a_pass_the_start_runs_at_once(job: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    started: list[str] = []
    _start(job, tmp_path, monkeypatch, lambda *args, **kwargs: started.append(job))
    assert started == [job]


@pytest.mark.feature("tick-job-starts-handed-over")
def test_a_failed_start_is_named_in_the_log(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def popen(*args: Any, **kwargs: Any) -> None:
        raise OSError("no process left")

    with pool.running():
        _start("note index", tmp_path, monkeypatch, popen)
    assert "note index not started: no process left" in capsys.readouterr().err
