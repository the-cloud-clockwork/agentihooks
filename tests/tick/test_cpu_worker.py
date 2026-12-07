"""The bounded CPU worker runs named jobs in one spawned child, replaces it after any failure and never runs a job
whose deadline passed before its turn."""

import os
import threading
import time
from typing import Any

import pytest

from scripts.tick import cpu_worker
from scripts.tick.deadline import Deadline

pytestmark = pytest.mark.unit

HERE = "tests.tick.test_cpu_worker"
ECHO, BOOM, NAP, DIE, BIG, PID = (f"{HERE}.{name}" for name in ("echo", "boom", "nap", "die", "big", "pid"))
JOBS = frozenset({ECHO, BOOM, NAP, DIE, BIG, PID})


def echo(payload: Any) -> Any:
    return {"echo": payload, "pid": os.getpid()}


def boom(payload: Any) -> Any:
    raise ValueError(f"bad payload {payload}")


def nap(seconds: float) -> float:
    time.sleep(seconds)
    return seconds


def die(payload: Any) -> Any:
    os._exit(3)


def big(size: int) -> bytes:
    return b"x" * size


def pid(payload: Any) -> int:
    return os.getpid()


@pytest.fixture
def worker() -> Any:
    found = cpu_worker.Worker(JOBS, payload_limit=4096, reply_limit=4096)
    yield found
    found.stop()


def _soon(seconds: float = 30.0) -> Deadline:
    return Deadline.after(seconds)


@pytest.mark.feature("bounded-cpu-worker")
def test_a_job_runs_in_a_spawned_child_and_returns_plain_data_with_its_cpu(worker: cpu_worker.Worker) -> None:
    reply = worker.run(ECHO, {"a": [1, 2]}, _soon())
    assert reply.value == {"echo": {"a": [1, 2]}, "pid": reply.pid}
    assert reply.pid != os.getpid()
    assert reply.cpu_s >= 0.0
    assert worker.live() == 1


@pytest.mark.feature("bounded-cpu-worker")
def test_the_child_serves_later_jobs_without_a_respawn(worker: cpu_worker.Worker) -> None:
    first = worker.run(PID, None, _soon())
    assert worker.run(PID, None, _soon()).value == first.value


@pytest.mark.feature("bounded-cpu-worker")
def test_a_job_that_raises_fails_and_leaves_the_child_serving(worker: cpu_worker.Worker) -> None:
    first = worker.run(PID, None, _soon()).value
    with pytest.raises(cpu_worker.WorkerError, match="ValueError: bad payload 7"):
        worker.run(BOOM, 7, _soon())
    assert worker.run(PID, None, _soon()).value == first


@pytest.mark.feature("bounded-cpu-worker")
def test_a_job_past_its_deadline_terminates_and_reaps_its_child_and_the_next_job_gets_a_fresh_one(
    worker: cpu_worker.Worker,
) -> None:
    first = worker.run(PID, None, _soon()).value
    with pytest.raises(cpu_worker.WorkerTimeout):
        worker.run(NAP, 30.0, _soon(0.5))
    assert worker.live() == 0
    assert worker.run(PID, None, _soon()).value != first


@pytest.mark.feature("bounded-cpu-worker")
def test_a_crashed_child_fails_its_job_and_the_next_job_gets_a_fresh_one(worker: cpu_worker.Worker) -> None:
    with pytest.raises(cpu_worker.WorkerError):
        worker.run(DIE, None, _soon())
    assert worker.live() == 0
    assert worker.run(ECHO, 1, _soon()).value["echo"] == 1


@pytest.mark.feature("bounded-cpu-worker")
def test_an_oversize_reply_fails_its_job_and_reaps_the_child(worker: cpu_worker.Worker) -> None:
    with pytest.raises(cpu_worker.Oversize):
        worker.run(BIG, 10_000, _soon())
    assert worker.live() == 0
    assert worker.run(BIG, 10, _soon()).value == b"x" * 10


@pytest.mark.feature("bounded-cpu-worker")
def test_an_oversize_payload_is_refused_before_it_reaches_a_child(worker: cpu_worker.Worker) -> None:
    with pytest.raises(cpu_worker.Oversize):
        worker.run(ECHO, b"x" * 10_000, _soon())
    assert worker.live() == 0


@pytest.mark.feature("bounded-cpu-worker")
def test_a_job_the_worker_does_not_name_is_refused(worker: cpu_worker.Worker) -> None:
    with pytest.raises(cpu_worker.WorkerError, match="is not a worker job"):
        worker.run("os.getpid", None, _soon())
    assert worker.live() == 0


@pytest.mark.feature("bounded-cpu-worker")
def test_a_job_whose_deadline_passes_while_it_waits_for_the_single_flight_never_starts(
    worker: cpu_worker.Worker,
) -> None:
    worker.run(PID, None, _soon())
    started = threading.Event()
    failures: list[BaseException] = []

    def long() -> None:
        started.set()
        try:
            worker.run(NAP, 2.0, _soon())
        except cpu_worker.WorkerError as exc:
            failures.append(exc)

    holder = threading.Thread(target=long)
    holder.start()
    assert started.wait(10)
    time.sleep(0.2)
    with pytest.raises(cpu_worker.Expired):
        worker.run(ECHO, 1, _soon(0.3))
    holder.join(10)
    assert failures == []
    assert worker.run(ECHO, 2, _soon()).value["echo"] == 2


@pytest.mark.feature("bounded-cpu-worker")
def test_an_expired_deadline_starts_no_job(worker: cpu_worker.Worker) -> None:
    with pytest.raises(cpu_worker.Expired):
        worker.run(ECHO, 1, Deadline.after(0.0))
    assert worker.live() == 0


@pytest.mark.feature("bounded-cpu-worker")
def test_the_single_flight_is_released_after_a_failed_job(worker: cpu_worker.Worker) -> None:
    with pytest.raises(cpu_worker.WorkerTimeout):
        worker.run(NAP, 30.0, _soon(0.5))
    assert worker.run(ECHO, 3, _soon(5.0)).value["echo"] == 3


@pytest.mark.feature("bounded-cpu-worker")
def test_stop_reaps_the_child_and_the_worker_never_keeps_more_than_one(worker: cpu_worker.Worker) -> None:
    for _ in range(3):
        worker.run(PID, None, _soon())
        assert worker.live() == 1
    worker.stop()
    assert worker.live() == 0
