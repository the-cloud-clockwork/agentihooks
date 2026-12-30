import pickle
import threading
from typing import Any

import pytest

from scripts.feature_checks import cpu_worker_expiry
from scripts.swarm import fresh_proof
from scripts.tick import cpu_worker
from scripts.tick.deadline import Deadline
from tests.tick.test_cpu_worker import ECHO

pytestmark = pytest.mark.unit


def _cancel_only_run(self: cpu_worker.Worker, name: str, payload: Any, deadline: Deadline) -> cpu_worker.Reply:
    if deadline.expired:
        raise cpu_worker.Expired(f"job {name} waited past its deadline for the worker")
    data = pickle.dumps((name, payload))
    if len(data) > self.payload_limit:
        raise cpu_worker.Oversize(f"job {name} sends {len(data)} bytes, over the {self.payload_limit} byte limit")
    conn = self._started()
    fired = threading.Event()
    timer = threading.Timer(deadline.remaining, cpu_worker._expire, (self._child, fired))
    timer.start()
    try:
        conn.send_bytes(data)
        if not conn.poll(deadline.remaining):
            raise cpu_worker.WorkerTimeout(f"job {name} gave no reply before its deadline")
        raw = conn.recv_bytes(self.reply_limit)
        status, value, pid, cpu_s = pickle.loads(raw)
    except Exception as exc:
        error = self._failed(name, conn, exc, fired.is_set())
        if error is exc:
            raise
        raise error from exc
    finally:
        timer.cancel()
    if status != "ok":
        raise cpu_worker.WorkerError(f"job {name} failed in the worker: {value}")
    return cpu_worker.Reply(value, pid, cpu_s)


@pytest.mark.feature("cpu-worker-expiry-single-flight")
def test_the_registered_expiry_check_rejects_the_previous_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cpu_worker.Worker, "_run", _cancel_only_run)
    assert not fresh_proof.CHECKS["cpu-worker-expiry"]()


@pytest.mark.feature("cpu-worker-expiry-single-flight")
def test_a_running_expiry_finishes_before_the_next_job_can_reuse_its_child() -> None:
    assert cpu_worker_expiry.completed()


@pytest.mark.feature("cpu-worker-expiry-single-flight")
def test_cancelling_an_expiry_before_it_fires_preserves_the_child() -> None:
    worker = cpu_worker.Worker(frozenset({ECHO}))
    try:
        first = worker.run(ECHO, "first", Deadline.after(30))
        second = worker.run(ECHO, "second", Deadline.after(30))
        assert second.value["echo"] == "second"
        assert first.pid == second.pid
        assert worker.live() == 1
    finally:
        worker.close()
