"""The bounded CPU worker runs named jobs in one spawned child, replaces it at once after any failure, never runs a job
whose deadline passed before its turn and starts no child once closed."""

import ast
import gc
import inspect
import os
import pickle
import struct
import sys
import textwrap
import threading
import time
from collections.abc import Iterator
from multiprocessing import Pipe
from multiprocessing.connection import Connection
from subprocess import Popen, TimeoutExpired
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock

import pytest

from scripts.tick import cpu_worker
from scripts.tick.deadline import Deadline

pytestmark = pytest.mark.unit

HERE = "tests.tick.test_cpu_worker"
ECHO, BOOM, NAP, DIE, BIG, PID, LOADED, HALF = (
    f"{HERE}.{name}" for name in ("echo", "boom", "nap", "die", "big", "pid", "loaded", "half")
)
JOBS = frozenset({ECHO, BOOM, NAP, DIE, BIG, PID, LOADED, HALF})
STALL = "TICK_CPU_WORKER_TEST_STALL_S"

if os.environ.get(STALL):
    time.sleep(float(os.environ[STALL]))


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


def loaded(module: str) -> bool:
    return module in sys.modules


def half(size: int) -> None:
    conn = next(found for found in gc.get_objects() if isinstance(found, Connection) and not found.closed)
    os.write(conn.fileno(), struct.pack("!i", size) + b"x" * 16)
    time.sleep(60)


@pytest.fixture
def worker() -> Iterator[cpu_worker.Worker]:
    found = cpu_worker.Worker(JOBS, payload_limit=4096, reply_limit=4096)
    yield found
    found.close()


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
def test_a_started_worker_has_a_child_before_its_first_job_that_imported_its_jobs_module(
    worker: cpu_worker.Worker,
) -> None:
    worker.start()
    assert worker.live() == 1
    assert worker.run(LOADED, HERE, _soon()).value is True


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
def test_a_job_past_its_deadline_reaps_its_child_and_a_fresh_one_starts_at_once(worker: cpu_worker.Worker) -> None:
    first = worker.run(PID, None, _soon()).value
    with pytest.raises(cpu_worker.WorkerTimeout, match=f"job {NAP} gave no reply before its deadline"):
        worker.run(NAP, 30.0, _soon(0.5))
    assert worker.live() == 1
    assert worker.run(PID, None, _soon()).value != first


@pytest.mark.feature("bounded-cpu-worker")
def test_a_crashed_child_fails_its_job_and_a_fresh_one_starts_at_once(worker: cpu_worker.Worker) -> None:
    first = worker.run(PID, None, _soon()).value
    with pytest.raises(cpu_worker.WorkerError, match=f"job {DIE} lost its worker: (EOFError|ConnectionResetError)"):
        worker.run(DIE, None, _soon())
    assert worker.live() == 1
    assert worker.run(PID, None, _soon()).value != first


@pytest.mark.feature("bounded-cpu-worker")
def test_an_oversize_reply_fails_its_job_and_replaces_the_child(worker: cpu_worker.Worker) -> None:
    first = worker.run(PID, None, _soon()).value
    with pytest.raises(cpu_worker.Oversize, match=f"job {BIG} replied over the 4096 byte limit"):
        worker.run(BIG, 10_000, _soon())
    assert worker.live() == 1
    assert worker.run(PID, None, _soon()).value != first
    assert worker.run(BIG, 10, _soon()).value == b"x" * 10


@pytest.mark.feature("bounded-cpu-worker")
def test_an_oversize_payload_is_refused_before_it_reaches_a_child(worker: cpu_worker.Worker) -> None:
    with pytest.raises(cpu_worker.Oversize, match=f"job {ECHO} sends .* bytes, over the 4096 byte limit"):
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
    holder.join(30)
    assert failures == []
    assert worker.run(ECHO, 2, _soon()).value["echo"] == 2


@pytest.mark.feature("bounded-cpu-worker")
def test_an_expired_deadline_starts_no_job(worker: cpu_worker.Worker) -> None:
    with pytest.raises(cpu_worker.Expired, match=f"job {ECHO} waited past its deadline for the worker"):
        worker.run(ECHO, 1, Deadline.after(0.0))
    assert worker.live() == 0


@pytest.mark.feature("bounded-cpu-worker")
def test_the_single_flight_is_released_after_a_failed_job(worker: cpu_worker.Worker) -> None:
    with pytest.raises(cpu_worker.WorkerTimeout):
        worker.run(NAP, 30.0, _soon(0.5))
    assert worker.run(ECHO, 3, _soon()).value["echo"] == 3


@pytest.mark.feature("bounded-cpu-worker")
def test_closing_the_worker_fails_a_running_job_reaps_its_child_and_starts_no_other(
    worker: cpu_worker.Worker,
) -> None:
    worker.run(PID, None, _soon())
    failures: list[BaseException] = []

    def long() -> None:
        try:
            worker.run(NAP, 30.0, _soon())
        except cpu_worker.WorkerError as exc:
            failures.append(exc)

    holder = threading.Thread(target=long)
    holder.start()
    time.sleep(1.0)
    worker.close()
    holder.join(30)
    assert [(type(exc), str(exc)) for exc in failures] == [
        (cpu_worker.WorkerError, f"job {NAP} lost its worker when the worker closed")
    ]
    assert worker.live() == 0
    with pytest.raises(cpu_worker.WorkerError, match="closed"):
        worker.run(ECHO, 1, _soon())
    assert worker.live() == 0
    worker.start()
    assert worker.run(ECHO, 4, _soon()).value["echo"] == 4


@pytest.mark.feature("bounded-cpu-worker")
def test_opening_a_closed_worker_starts_no_child_until_its_next_job(worker: cpu_worker.Worker) -> None:
    worker.close()
    worker.open()
    assert worker.live() == 0
    assert worker.run(ECHO, 5, _soon()).value["echo"] == 5
    assert worker.live() == 1


@pytest.mark.feature("bounded-cpu-worker")
def test_the_worker_never_keeps_more_than_one_child_and_close_reaps_it(worker: cpu_worker.Worker) -> None:
    for _ in range(3):
        worker.run(PID, None, _soon())
        assert worker.live() == 1
    worker.close()
    assert worker.live() == 0


@pytest.mark.feature("bounded-cpu-worker")
def test_the_controller_starts_the_worker_in_its_run_and_closes_it_when_the_run_ends() -> None:
    from scripts.swarm import controller

    tree = ast.parse(textwrap.dedent(inspect.getsource(controller.main)))
    (guarded,) = [node for node in ast.walk(tree) if isinstance(node, ast.Try) and node.finalbody]
    started = [ast.unparse(node) for node in guarded.body]
    closed = [ast.unparse(node) for node in guarded.finalbody]
    assert started[0] == "cpu_worker.WORKER.start()"
    assert "cpu_worker.WORKER.close()" in closed


@pytest.mark.feature("bounded-cpu-worker")
def test_the_child_loop_answers_each_job_with_its_status_pid_and_cpu_until_the_parent_closes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = iter([10.0, 10.25, 20.0, 20.5])
    monkeypatch.setattr(cpu_worker, "_cpu_s", lambda: next(clock))
    parent, child = Pipe()
    loop = threading.Thread(target=cpu_worker.serve, args=(child, frozenset({ECHO, BOOM})))
    loop.start()
    parent.send_bytes(pickle.dumps((ECHO, 7)))
    assert parent.poll(10)
    status, value, served_by, cpu_s = pickle.loads(parent.recv_bytes())
    assert (status, value["echo"], served_by, cpu_s) == ("ok", 7, os.getpid(), 0.25)
    parent.send_bytes(pickle.dumps((BOOM, 2)))
    assert parent.poll(10)
    assert pickle.loads(parent.recv_bytes()) == ("error", "ValueError: bad payload 2", os.getpid(), 0.5)
    parent.close()
    loop.join(10)
    assert not loop.is_alive()


@pytest.mark.feature("bounded-cpu-worker")
def test_a_job_s_cpu_counts_user_and_system_seconds_together(monkeypatch: pytest.MonkeyPatch) -> None:
    used = SimpleNamespace(ru_utime=2.0, ru_stime=0.5)
    asked: list[Any] = []
    monkeypatch.setattr(cpu_worker.resource, "getrusage", lambda who: asked.append(who) or used)
    assert cpu_worker._cpu_s() == 2.5
    assert asked == [cpu_worker.resource.RUSAGE_SELF]


@pytest.mark.feature("bounded-cpu-worker")
def test_the_child_loop_imports_each_job_s_own_module_before_its_first_job(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delitem(sys.modules, "json.tool", raising=False)
    parent, child = Pipe()
    parent.close()
    cpu_worker.serve(child, frozenset({"json.tool.main"}))
    assert "json.tool" in sys.modules


@pytest.mark.feature("bounded-cpu-worker")
def test_a_new_worker_is_open_and_has_no_child() -> None:
    fresh = cpu_worker.Worker(JOBS)
    assert (fresh._closed, fresh.live()) == (False, 0)


@pytest.mark.feature("bounded-cpu-worker")
def test_the_child_is_a_named_daemon_spawned_process(worker: cpu_worker.Worker) -> None:
    worker.start()
    child = worker._child
    assert child is not None
    assert isinstance(child, Popen)
    assert cast(list[str], child.args)[:3] == [sys.executable, "-c", cpu_worker.ENTRYPOINT]
    assert worker.run(PID, None, _soon()).value == child.pid
    worker.close()
    assert child.poll() is not None


@pytest.mark.feature("bounded-cpu-worker")
def test_dropping_a_child_that_outlives_terminate_waits_the_reap_bound_before_and_after_kill() -> None:
    calls: list[tuple[str, Any]] = []

    def wait(timeout: float) -> None:
        calls.append(("wait", timeout))
        if len(calls) == 2:
            raise TimeoutExpired("worker", timeout)

    child = SimpleNamespace(
        terminate=lambda: calls.append(("terminate", None)),
        wait=wait,
        kill=lambda: calls.append(("kill", None)),
    )
    fresh = cpu_worker.Worker(JOBS)
    fresh._child = cast(Any, child)
    fresh._drop()
    assert calls == [
        ("terminate", None),
        ("wait", cpu_worker.REAP_S),
        ("kill", None),
        ("wait", cpu_worker.REAP_S),
    ]
    assert (fresh._child, fresh._conn) == (None, None)


@pytest.mark.feature("bounded-cpu-worker")
def test_a_job_whose_deadline_passed_after_it_took_the_single_flight_names_itself(worker: cpu_worker.Worker) -> None:
    with pytest.raises(cpu_worker.Expired, match=f"^job {ECHO} waited past its deadline for the worker$"):
        worker._run(ECHO, 1, Deadline.after(-1.0))
    assert worker.live() == 0


@pytest.mark.feature("bounded-cpu-worker")
def test_a_payload_exactly_at_the_limit_reaches_the_child(worker: cpu_worker.Worker) -> None:
    worker.payload_limit = len(pickle.dumps((ECHO, "fits")))
    assert worker.run(ECHO, "fits", _soon()).value["echo"] == "fits"


@pytest.mark.feature("bounded-cpu-worker")
def test_a_closed_worker_refuses_a_job_with_its_exact_reason(worker: cpu_worker.Worker) -> None:
    worker.close()
    with pytest.raises(cpu_worker.WorkerError, match="^the worker is closed$"):
        worker.run(ECHO, 1, _soon())


@pytest.mark.feature("bounded-cpu-worker")
def test_a_live_child_without_its_connection_is_replaced(worker: cpu_worker.Worker) -> None:
    worker.start()
    old = worker._child
    worker._conn = None
    conn = worker._started()
    assert conn is not None and conn is worker._conn
    assert worker._child is not old and worker.live() == 1


@pytest.mark.feature("bounded-cpu-worker")
def test_a_connection_without_its_child_is_replaced(worker: cpu_worker.Worker) -> None:
    worker.start()
    old = worker._child
    assert old is not None
    worker._child = None
    try:
        conn = worker._started()
        assert conn is worker._conn and worker.live() == 1
    finally:
        old.terminate()
        old.wait(cpu_worker.REAP_S)


@pytest.mark.feature("bounded-cpu-worker")
def test_opening_a_closed_worker_clears_its_closed_flag_to_false(worker: cpu_worker.Worker) -> None:
    worker.close()
    worker.open()
    assert worker._closed is False


@pytest.mark.feature("bounded-cpu-worker")
@pytest.mark.wall_clock
def test_a_child_that_never_reads_a_large_payload_times_out_its_job_and_is_reaped(
    worker: cpu_worker.Worker, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(STALL, "60")
    worker.payload_limit = 16 * 1024 * 1024
    worker.start()
    stalled = worker._child
    started = time.monotonic()
    with pytest.raises(cpu_worker.WorkerTimeout, match=f"^job {ECHO} gave no reply before its deadline$"):
        worker.run(ECHO, b"x" * (8 * 1024 * 1024), _soon(1.0))
    assert time.monotonic() - started < 15.0
    assert stalled is not None and stalled.poll() is not None
    assert worker._flight.acquire(blocking=False)
    worker._flight.release()


@pytest.mark.feature("bounded-cpu-worker")
@pytest.mark.wall_clock
def test_a_child_that_stalls_midway_through_its_reply_times_out_its_job_and_is_reaped(
    worker: cpu_worker.Worker,
) -> None:
    worker.start()
    stalled = worker._child
    started = time.monotonic()
    with pytest.raises(cpu_worker.WorkerTimeout, match=f"^job {HALF} gave no reply before its deadline$"):
        worker.run(HALF, 1000, _soon(1.0))
    assert time.monotonic() - started < 15.0
    assert stalled is not None and stalled.poll() is not None
    assert worker.run(ECHO, 2, _soon()).value["echo"] == 2


@pytest.mark.feature("bounded-cpu-worker")
def test_close_waits_for_a_paused_replacement_and_reaps_the_child_it_published(
    worker: cpu_worker.Worker, monkeypatch: pytest.MonkeyPatch
) -> None:
    started, go = threading.Event(), threading.Event()
    made: list[Popen[bytes]] = []

    def process(*args: Any, **kwargs: Any) -> Popen[bytes]:
        child = cast(Popen[bytes], Popen(*args, **kwargs))
        made.append(child)
        started.set()
        go.wait(30)
        return child

    monkeypatch.setattr(cpu_worker.subprocess, "Popen", process)
    replacing = threading.Thread(target=worker.start)
    replacing.start()
    assert started.wait(30)
    closing = threading.Thread(target=worker.close)
    closing.start()
    closing.join(0.5)
    assert closing.is_alive()
    go.set()
    replacing.join(30)
    closing.join(30)
    assert worker.live() == 0
    assert (worker._child, worker._conn) == (None, None)
    assert [found.poll() is not None for found in made] == [True]


@pytest.mark.feature("bounded-cpu-worker")
def test_a_job_that_replied_in_time_leaves_its_child_alive_after_its_deadline(worker: cpu_worker.Worker) -> None:
    first = worker.run(PID, None, _soon()).value
    assert worker.run(PID, None, _soon(1.0)).value == first
    time.sleep(2.0)
    assert worker.live() == 1
    assert worker.run(PID, None, _soon()).value == first


@pytest.mark.feature("bounded-cpu-worker")
def test_expiring_a_job_signals_expiry_and_terminates_its_child() -> None:
    fired = threading.Event()
    calls: list[str] = []
    child = SimpleNamespace(terminate=lambda: calls.append("terminate"))
    cpu_worker._expire(cast(Any, child), fired)
    assert fired.is_set()
    assert calls == ["terminate"]


@pytest.mark.feature("bounded-cpu-worker")
def test_expiring_a_job_without_a_child_still_signals_expiry() -> None:
    fired = threading.Event()
    cpu_worker._expire(None, fired)
    assert fired.is_set()


@pytest.mark.feature("bounded-cpu-worker")
def test_an_expired_transport_replaces_the_child_and_preserves_its_timeout_reason(
    worker: cpu_worker.Worker, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(worker, "_replace", lambda: calls.append("replace"))
    conn = cast(Connection, SimpleNamespace(closed=False))
    error = worker._failed(ECHO, conn, EOFError(), expired=True)
    assert type(error) is cpu_worker.WorkerTimeout
    assert str(error) == f"job {ECHO} gave no reply before its deadline"
    assert calls == ["replace"]


@pytest.mark.feature("bounded-cpu-worker")
def test_the_transport_timer_terminates_its_child_and_forwards_expiry(
    worker: cpu_worker.Worker, monkeypatch: pytest.MonkeyPatch
) -> None:
    child = Mock(spec=Popen)
    conn = Mock(spec=Connection, closed=False)
    conn.send_bytes.side_effect = EOFError()
    replaced = Mock()
    timer = Mock()
    timer_factory = Mock(return_value=timer)

    def expire() -> None:
        _, callback, args = timer_factory.call_args.args
        callback(*args)

    timer.start.side_effect = expire
    monkeypatch.setattr(worker, "_child", child)
    monkeypatch.setattr(worker, "_started", lambda: conn)
    monkeypatch.setattr(worker, "_replace", replaced)
    monkeypatch.setattr(cpu_worker.threading, "Timer", timer_factory)
    with pytest.raises(cpu_worker.WorkerTimeout) as raised:
        worker._run(ECHO, "payload", Deadline.after(7, clock=lambda: 0.0))
    assert str(raised.value) == f"job {ECHO} gave no reply before its deadline"
    interval, callback, args = timer_factory.call_args.args
    assert interval == 7
    assert callback is cpu_worker._expire
    assert args[0] is child
    assert args[1].is_set()
    child.terminate.assert_called_once_with()
    replaced.assert_called_once_with()
    timer.start.assert_called_once_with()
    timer.cancel.assert_called_once_with()


@pytest.mark.feature("bounded-cpu-worker")
def test_the_transport_poll_uses_the_remaining_deadline_and_cancels_its_timer(
    worker: cpu_worker.Worker, monkeypatch: pytest.MonkeyPatch
) -> None:
    conn = Mock(spec=Connection)
    conn.poll.return_value = True
    conn.recv_bytes.return_value = pickle.dumps(("ok", {"echo": "payload"}, 12345, 0.25))
    timer = Mock()
    timer_factory = Mock(return_value=timer)
    monkeypatch.setattr(worker, "_started", lambda: conn)
    monkeypatch.setattr(cpu_worker.threading, "Timer", timer_factory)
    reply = worker._run(ECHO, "payload", Deadline.after(7, clock=lambda: 0.0))
    assert reply == cpu_worker.Reply({"echo": "payload"}, 12345, 0.25)
    conn.send_bytes.assert_called_once_with(pickle.dumps((ECHO, "payload")))
    conn.poll.assert_called_once_with(7)
    conn.recv_bytes.assert_called_once_with(worker.reply_limit)
    timer.start.assert_called_once_with()
    timer.cancel.assert_called_once_with()


@pytest.mark.feature("bounded-cpu-worker")
def test_a_poll_that_times_out_before_its_timer_fires_raises_its_own_timeout_and_replaces_the_child(
    worker: cpu_worker.Worker, monkeypatch: pytest.MonkeyPatch
) -> None:
    conn = Mock(spec=Connection, closed=False)
    conn.poll.return_value = False
    replaced = Mock()
    timer = Mock()
    timer_factory = Mock(return_value=timer)
    monkeypatch.setattr(worker, "_started", lambda: conn)
    monkeypatch.setattr(worker, "_replace", replaced)
    monkeypatch.setattr(cpu_worker.threading, "Timer", timer_factory)
    with pytest.raises(cpu_worker.WorkerTimeout) as raised:
        worker._run(ECHO, "payload", Deadline.after(7, clock=lambda: 0.0))
    assert str(raised.value) == f"job {ECHO} gave no reply before its deadline"
    assert raised.value.__cause__ is None
    assert not timer_factory.call_args.args[2][1].is_set()
    conn.poll.assert_called_once_with(7)
    conn.recv_bytes.assert_not_called()
    replaced.assert_called_once_with()
    timer.start.assert_called_once_with()
    timer.cancel.assert_called_once_with()
