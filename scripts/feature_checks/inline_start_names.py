"""Live check that the detached hook job and the tick's worker child, both started from inline code, give the
connection list of a message server their program and this host, never ``-c`` or a word they were given."""

import os
import pickle
import socket
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.tick import cpu_worker
from scripts.tick.deadline import Deadline

NAME = f"{__name__}.name"
WAIT_S = 25


def name(_payload: object = None) -> str:
    """The name this process gives its connections."""
    from scripts.events import nats

    return nats.connection_name()


def write_name(path: str) -> None:
    Path(path).write_text(name())


def hook_job() -> str:
    """The name a detached hook job gives its connections, read from a child started with the hook's own code."""
    from hooks import _async

    with TemporaryDirectory() as folder:
        job, answer = Path(folder) / "job", Path(folder) / "name"
        job.write_bytes(pickle.dumps((write_name, (str(answer),), {})))
        env = {key: value for key, value in os.environ.items() if not key.startswith("AGENTIHOOKS_OWNED_")}
        env["PYTHONPATH"] = os.pathsep.join(sys.path)
        code = _async._WORKER  # pyright: ignore[reportPrivateUsage]
        words = [str(job), str(WAIT_S), "some-task"]
        subprocess.run([sys.executable, "-c", code, *words], env=env, check=True, timeout=WAIT_S)
        return answer.read_text()


def tick_worker() -> str:
    """The name the tick's worker child gives its connections, asked from a child its own class starts."""
    worker = cpu_worker.Worker(frozenset({NAME}))
    try:
        return str(worker.run(NAME, None, Deadline.after(WAIT_S)).value)
    finally:
        worker.close()


def named() -> bool:
    """Whether both children name their program and this host."""
    host = socket.gethostname()
    return hook_job() == f"hook-job@{host}" and tick_worker() == f"tick-worker@{host}"
