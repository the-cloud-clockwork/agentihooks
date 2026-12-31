"""One bounded spawned worker process per controller that runs named plain data computations off its threads.

The controller starts the child, which imports its jobs' modules before the first job, and closes it when it stops.
A caller waits for the single flight inside its own deadline, so a job whose deadline passed before its turn never
starts. A timeout, a crash, a malformed or oversize reply terminates and reaps the child and starts a fresh one at
once; the dead child's late reply is never read. There is no inline fallback in the caller's process.
"""

import atexit
import importlib
import json
import os
import pickle
import resource
import subprocess
import sys
import threading
from dataclasses import dataclass
from multiprocessing import get_context
from multiprocessing.connection import Connection
from typing import Any, cast

from scripts.tick.deadline import Deadline

PAYLOAD_LIMIT = 64 * 1024 * 1024
REPLY_LIMIT = 4 * 1024 * 1024
RANK = "scripts.swarm.dispatcher.rank_plan"
QUOTA = "scripts.tick.quota_compute.compute"
HEALTH = "scripts.swarm.health.compute.compute"
NIGHT_WATCH = "scripts.tick.night_watch.decide"
JOBS = frozenset({RANK, QUOTA, HEALTH, NIGHT_WATCH})
REAP_S = 5.0
ENTRYPOINT = (
    "import json, sys; "
    "sys.path[:] = json.loads(sys.argv[2]); "
    "from multiprocessing.connection import Connection; "
    "from scripts.tick.cpu_worker import serve; "
    "sys.argv[0] = 'tick-worker'; "
    "serve(Connection(int(sys.argv[1])), frozenset(sys.argv[3:]))"
)


class WorkerError(RuntimeError):
    """The worker could not return the job's result."""


class Expired(WorkerError):
    """The job's deadline passed before it could start."""


class Oversize(WorkerError):
    """The job's payload or the child's reply is larger than its limit."""


class WorkerTimeout(WorkerError):
    """The child did not reply before the job's deadline."""


@dataclass(frozen=True)
class Reply:
    """A job's plain data result, the child process id that computed it and the CPU seconds the job took there."""

    value: Any
    pid: int
    cpu_s: float


def _cpu_s() -> float:
    used = resource.getrusage(resource.RUSAGE_SELF)
    return used.ru_utime + used.ru_stime


def _job(name: str) -> Any:
    module, _, attr = name.rpartition(".")
    return getattr(importlib.import_module(module), attr)


def _expire(child: subprocess.Popen[bytes] | None, fired: threading.Event) -> None:
    fired.set()
    if child is not None:
        child.terminate()


def serve(conn: Connection, jobs: frozenset[str] = JOBS) -> None:
    """Import the modules of ``jobs``, then run each job the parent sends on ``conn`` and send back its status,
    value, process id and CPU seconds."""
    for name in sorted(jobs):
        importlib.import_module(name.rpartition(".")[0])
    while True:
        try:
            raw = conn.recv_bytes()
        except EOFError:
            return
        started = _cpu_s()
        try:
            name, payload = pickle.loads(raw)
            reply: tuple[str, Any] = ("ok", _job(name)(payload))
        except Exception as exc:  # noqa: BLE001
            reply = ("error", f"{type(exc).__name__}: {exc}")
        conn.send_bytes(pickle.dumps((*reply, os.getpid(), _cpu_s() - started)))


class Worker:
    """The controller's one computation child: started with the controller, replaced at once after any failure and
    closed with the controller."""

    def __init__(
        self, jobs: frozenset[str] = JOBS, payload_limit: int = PAYLOAD_LIMIT, reply_limit: int = REPLY_LIMIT
    ) -> None:
        """Take the jobs the worker may run and bound the bytes a job may send and a reply may return."""
        self.jobs = jobs
        self.payload_limit = payload_limit
        self.reply_limit = reply_limit
        self._flight = threading.Lock()
        self._life = threading.Lock()
        self._child: subprocess.Popen[bytes] | None = None
        self._conn: Connection | None = None
        self._closed = False

    def run(self, name: str, payload: Any, deadline: Deadline) -> Reply:
        """Run job ``name`` on ``payload`` in the child before ``deadline``, waiting for the single flight inside it."""
        if name not in self.jobs:
            raise WorkerError(f"job {name} is not a worker job")
        if deadline.expired or not self._flight.acquire(timeout=deadline.remaining):
            raise Expired(f"job {name} waited past its deadline for the worker")
        try:
            return self._run(name, payload, deadline)
        finally:
            self._flight.release()

    def _run(self, name: str, payload: Any, deadline: Deadline) -> Reply:
        if deadline.expired:
            raise Expired(f"job {name} waited past its deadline for the worker")
        data = pickle.dumps((name, payload))
        if len(data) > self.payload_limit:
            raise Oversize(f"job {name} sends {len(data)} bytes, over the {self.payload_limit} byte limit")
        conn = self._started()
        fired = threading.Event()
        timer = threading.Timer(deadline.remaining, _expire, (self._child, fired))
        timer.start()
        try:
            conn.send_bytes(data)
            if not conn.poll(deadline.remaining):
                raise WorkerTimeout(f"job {name} gave no reply before its deadline")
            raw = conn.recv_bytes(self.reply_limit)
            status, value, pid, cpu_s = pickle.loads(raw)
        except Exception as exc:  # noqa: BLE001
            error = self._failed(name, conn, exc, fired.is_set())
            if error is exc:
                raise
            raise error from exc
        finally:
            timer.cancel()
            timer.join()
        if fired.is_set():
            self._replace()
            raise WorkerTimeout(f"job {name} gave no reply before its deadline")
        if status != "ok":
            raise WorkerError(f"job {name} failed in the worker: {value}")
        return Reply(value, pid, cpu_s)

    def _failed(self, name: str, conn: Connection, exc: Exception, expired: bool) -> WorkerError:
        closed = conn.closed
        self._replace()
        if isinstance(exc, WorkerError):
            return exc
        if expired:
            return WorkerTimeout(f"job {name} gave no reply before its deadline")
        if closed:
            return WorkerError(f"job {name} lost its worker when the worker closed")
        if isinstance(exc, OSError) and not isinstance(exc, (BrokenPipeError, ConnectionError)):
            return Oversize(f"job {name} replied over the {self.reply_limit} byte limit")
        return WorkerError(f"job {name} lost its worker: {type(exc).__name__}: {exc}")

    def _started(self) -> Connection:
        if self._closed:
            raise WorkerError("the worker is closed")
        if self._child is None or self._conn is None or self._child.poll() is not None:
            self._replace()
        return cast(Connection, self._conn)

    def open(self) -> None:
        """Open a closed worker without starting a child; its next job starts one."""
        self._closed = False

    def start(self) -> None:
        """Open the worker and start its child, which imports its jobs' modules before the first job arrives."""
        self.open()
        if self.live() == 0:
            self._replace()

    def _replace(self) -> None:
        with self._life:
            self._drop()
            if self._closed:
                return
            parent, child = get_context("spawn").Pipe()
            try:
                with child:
                    process = subprocess.Popen(
                        [
                            sys.executable,
                            "-c",
                            ENTRYPOINT,
                            str(child.fileno()),
                            json.dumps(sys.path),
                            *sorted(self.jobs),
                        ],
                        pass_fds=(child.fileno(),),
                    )
            except BaseException:
                parent.close()
                raise
            self._child, self._conn = process, parent

    def live(self) -> int:
        """Return how many children this worker has alive: zero or one."""
        return int(self._child is not None and self._child.poll() is None)

    def close(self) -> None:
        """Close the worker: terminate and reap its child, failing a job still waiting on it, and start no other."""
        with self._life:
            self._closed = True
            self._drop()

    def _drop(self) -> None:
        child, conn = self._child, self._conn
        self._child, self._conn = None, None
        if conn is not None:
            conn.close()
        if child is None:
            return
        child.terminate()
        try:
            child.wait(REAP_S)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait(REAP_S)


WORKER = Worker()
atexit.register(WORKER.close)
