import json
import os
import subprocess
import sys
from multiprocessing import Pipe
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts.tick import cpu_worker

pytestmark = pytest.mark.feature("cpu-worker-host-independent")

HOST = """
import json
import os
import sys
from pathlib import Path

from scripts.swarm import dispatcher
from scripts.swarm.health.compute import Snapshot
from scripts.swarm.health.findings import Limits
from scripts.tick.cpu_worker import HEALTH, JOBS, NIGHT_WATCH, RANK, Worker
from scripts.tick.deadline import Deadline

with Path(sys.argv[1]).open("a") as sentinel:
    sentinel.write("main\\n")

if __name__ == "__main__":
    sys.path.insert(0, str(Path(sys.argv[1]).parent / "jobs"))
    worker = Worker(JOBS | {"host_job.echo"})
    try:
        night = worker.run(NIGHT_WATCH, {
            "marks": {}, "now_ms": 123, "seats": [], "seat_clear": True, "running": False
        }, Deadline.after(30))
        rank = worker.run(RANK, dispatcher.Gathered(
            "host", dispatcher.SwarmConfig("host", "/repo", 0, 0, autonomy="observe"),
            {"tasks": []}, 123, None, None, {}, [], frozenset()
        ), Deadline.after(30))
        health = worker.run(HEALTH, Snapshot(
            {"tasks": [], "_meta": {"events": []}}, [], {}, Limits(),
            frozenset(), frozenset(), None, []
        ), Deadline.after(30))
        custom = worker.run("host_job.echo", {"import_path": True}, Deadline.after(30))
        replies = [night, rank, health, custom]
        print(json.dumps({
            "values": [reply.value for reply in replies],
            "pids": [reply.pid for reply in replies],
            "cpu": [reply.cpu_s for reply in replies],
            "host": os.getpid(),
            "live": worker.live()
        }))
    finally:
        worker.close()
    assert worker.live() == 0
"""


@pytest.mark.feature("cpu-worker-host-independent")
@pytest.mark.parametrize("mode", ["stdin", "command", "file", "module"])
def test_worker_jobs_ignore_the_host_entry_point(tmp_path: Path, mode: str) -> None:
    sentinel = tmp_path / "imports"
    host = tmp_path / "worker_host.py"
    host.write_text(HOST)
    jobs = tmp_path / "jobs"
    jobs.mkdir()
    (jobs / "host_job.py").write_text("def echo(value: object) -> object:\n    return value\n")
    commands = {
        "stdin": ["-", str(sentinel)],
        "command": ["-c", HOST, str(sentinel)],
        "file": [str(host), str(sentinel)],
        "module": ["-m", "worker_host", str(sentinel)],
    }
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(tmp_path), *sys.path]))
    result = subprocess.run(
        [sys.executable, *commands[mode]],
        input=HOST if mode == "stdin" else None,
        capture_output=True,
        text=True,
        timeout=90,
        env=env,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    observed = json.loads(result.stdout)
    assert observed["values"] == [
        {"generation": 0, "seats": [], "state": {"at": 123}, "actions": []},
        {"landed": None, "steps": []},
        [],
        {"import_path": True},
    ]
    assert len(set(observed["pids"])) == 1
    assert observed["pids"][0] != observed["host"]
    assert all(cpu >= 0 for cpu in observed["cpu"])
    assert observed["live"] == 1
    assert sentinel.read_text() == "main\n"


@pytest.mark.feature("cpu-worker-host-independent")
@pytest.mark.parametrize("error", [OSError("launch"), KeyboardInterrupt()])
def test_failed_start_closes_both_pipe_ends(monkeypatch: pytest.MonkeyPatch, error: BaseException) -> None:
    parent, child = Pipe()
    monkeypatch.setattr(cpu_worker, "get_context", lambda method: SimpleNamespace(Pipe=lambda: (parent, child)))
    monkeypatch.setattr(cpu_worker.subprocess, "Popen", Mock(side_effect=error))
    worker = cpu_worker.Worker()
    with pytest.raises(type(error)):
        worker.start()
    assert parent.closed
    assert child.closed
    assert worker._child is None
    assert worker._conn is None
