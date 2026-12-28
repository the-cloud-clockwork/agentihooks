import pickle
import threading
from multiprocessing.connection import Connection
from subprocess import Popen
from unittest.mock import Mock

import pytest

from scripts.tick import cpu_worker
from scripts.tick.deadline import Deadline
from tests.tick.test_cpu_worker import ECHO

pytestmark = pytest.mark.unit


@pytest.mark.feature("cpu-worker-expiry-single-flight")
def test_a_running_expiry_finishes_before_the_next_job_can_reuse_its_child(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    worker = cpu_worker.Worker(frozenset({ECHO}))
    child = Mock(spec=Popen)
    child.poll.return_value = None
    fresh = Mock(spec=Popen)
    fresh.poll.return_value = None
    conn = Mock(spec=Connection, closed=False)
    fresh_conn = Mock(spec=Connection, closed=False)
    entered = threading.Event()
    release = threading.Event()
    ended = threading.Event()
    callback = threading.Thread()
    timer = Mock()
    timers = Mock(return_value=timer)
    first_finished = threading.Event()
    expiry_after_first: list[bool] = []

    def terminate() -> None:
        entered.set()
        assert release.wait(10)
        expiry_after_first.append(first_finished.is_set())
        child.poll.return_value = -15
        ended.set()

    def finish_expiry() -> None:
        release.set()
        callback.join(10)
        assert not callback.is_alive()

    def receive(maxlength: int) -> bytes:
        nonlocal callback
        _, expire, args = timers.call_args.args
        callback = threading.Thread(target=expire, args=args)
        callback.start()
        assert entered.wait(10)
        return pickle.dumps(("ok", "first", 123, 0.1))

    def send(data: bytes) -> None:
        if first_finished.is_set():
            finish_expiry()
            if child.poll() is not None:
                raise EOFError("the previous job's expiry killed the reused child")

    def replace() -> None:
        worker._child, worker._conn = fresh, fresh_conn

    child.terminate.side_effect = terminate
    conn.poll.return_value = True
    conn.send_bytes.side_effect = send
    conn.recv_bytes.side_effect = receive
    fresh_conn.poll.return_value = True
    fresh_conn.recv_bytes.return_value = pickle.dumps(("ok", "second", 456, 0.2))
    timer.join.side_effect = finish_expiry
    worker._child, worker._conn = child, conn
    monkeypatch.setattr(worker, "_replace", replace)
    monkeypatch.setattr(cpu_worker.threading, "Timer", timers)
    first: cpu_worker.Reply | cpu_worker.WorkerError
    second: cpu_worker.Reply | cpu_worker.WorkerError
    try:
        try:
            first = worker.run(ECHO, "first", Deadline.after(30))
        except cpu_worker.WorkerError as exc:
            first = exc
        first_finished.set()
        try:
            second = worker.run(ECHO, "second", Deadline.after(30))
        except cpu_worker.WorkerError as exc:
            second = exc
        assert isinstance(second, cpu_worker.Reply), str(second)
        assert second == cpu_worker.Reply("second", 456, 0.2)
        assert isinstance(first, cpu_worker.WorkerTimeout)
        assert str(first) == f"job {ECHO} gave no reply before its deadline"
        assert ended.is_set()
        assert expiry_after_first == [False]
        child.terminate.assert_called_once_with()
    finally:
        release.set()
        if callback.ident is not None:
            callback.join(10)
        worker.close()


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
