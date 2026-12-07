"""One bounded spawned worker process per controller that runs named plain data computations off its threads.

A caller waits for the single flight inside its own deadline, so a job whose deadline passed before its turn never
starts. A timeout, a crash, a malformed or oversize reply terminates and reaps the child; the next job spawns a fresh
one and the dead child's late reply is never read. There is no inline fallback in the caller's process.
"""

import atexit
import importlib
import os
import pickle
import resource
import threading
from dataclasses import dataclass
from multiprocessing import get_context
from multiprocessing.connection import Connection
from multiprocessing.process import BaseProcess
from typing import Any

from scripts.tick.deadline import Deadline

PAYLOAD_LIMIT = 64 * 1024 * 1024
REPLY_LIMIT = 4 * 1024 * 1024
RANK = "scripts.swarm.dispatcher.rank_plan"
JOBS = frozenset({RANK})
REAP_S = 5.0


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


def serve(conn: Connection) -> None:
    """Run each job the parent sends on ``conn`` and send back its status, value, process id and CPU seconds."""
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
    """The controller's one computation child, spawned on first use and replaced after any failure."""

    def __init__(
        self, jobs: frozenset[str] = JOBS, payload_limit: int = PAYLOAD_LIMIT, reply_limit: int = REPLY_LIMIT
    ) -> None:
        """Take the jobs the worker may run and bound the bytes a job may send and a reply may return."""
        self.jobs = jobs
        self.payload_limit = payload_limit
        self.reply_limit = reply_limit
        self._flight = threading.Lock()
        self._child: BaseProcess | None = None
        self._conn: Connection | None = None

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
        try:
            conn.send_bytes(data)
        except OSError as exc:
            self.stop()
            raise WorkerError(f"job {name} lost its worker: {exc}") from exc
        try:
            if not conn.poll(deadline.remaining):
                raise WorkerTimeout(f"job {name} gave no reply before its deadline")
            raw = conn.recv_bytes(self.reply_limit)
            status, value, pid, cpu_s = pickle.loads(raw)
        except WorkerError:
            self.stop()
            raise
        except OSError as exc:
            self.stop()
            raise Oversize(f"job {name} replied over the {self.reply_limit} byte limit") from exc
        except Exception as exc:  # noqa: BLE001
            self.stop()
            raise WorkerError(f"job {name} lost its worker: {type(exc).__name__}: {exc}") from exc
        if status != "ok":
            raise WorkerError(f"job {name} failed in the worker: {value}")
        return Reply(value, pid, cpu_s)

    def _started(self) -> Connection:
        if self._child is not None and self._conn is not None and self._child.is_alive():
            return self._conn
        self.stop()
        parent, child = get_context("spawn").Pipe()
        process = get_context("spawn").Process(target=serve, args=(child,), name="tick-cpu-worker", daemon=True)
        process.start()
        child.close()
        self._child, self._conn = process, parent
        return parent

    def live(self) -> int:
        """Return how many children this worker has alive: zero or one."""
        return int(self._child is not None and self._child.is_alive())

    def stop(self) -> None:
        """Terminate and reap the child, dropping its connection so a late reply is never read."""
        child, conn = self._child, self._conn
        self._child, self._conn = None, None
        if conn is not None:
            conn.close()
        if child is None:
            return
        child.terminate()
        child.join(REAP_S)
        if child.is_alive():
            child.kill()
            child.join(REAP_S)


WORKER = Worker()
atexit.register(WORKER.stop)
