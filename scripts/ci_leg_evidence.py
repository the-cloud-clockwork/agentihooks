import faulthandler
import json
import os
import signal
import threading
import time
from pathlib import Path
from typing import Any

import pytest


def append_completed(path: Path, nodeid: str, seconds: float, cpu_seconds: float) -> None:
    with path.open("a") as stream:
        stream.write(json.dumps({"nodeid": nodeid, "seconds": seconds, "cpu_seconds": cpu_seconds}) + "\n")
        stream.flush()


class LegEvidence:
    def __init__(self, directory: Path, deadline: float, role: str) -> None:
        self.started = time.monotonic()
        self.deadline = deadline
        self.role = role
        self.directory = directory
        directory.mkdir(parents=True, exist_ok=True)
        self.stack = (directory / f"stacks-{os.getpid()}.txt").open("w")
        faulthandler.register(signal.SIGUSR2, file=self.stack, all_threads=True)
        self.timer = threading.Timer(max(0.0, deadline - time.monotonic()), self.capture)
        self.timer.daemon = True
        self.timer.start()

    def capture(self) -> None:
        cgroup = Path("/sys/fs/cgroup")
        counters = {
            name: (cgroup / name).read_text()
            for name in ("cpu.stat", "cpu.pressure", "memory.pressure", "io.pressure")
            if (cgroup / name).is_file()
        }
        snapshot = {
            "pid": os.getpid(),
            "role": self.role,
            "deadline": self.deadline,
            "elapsed": time.monotonic() - self.started,
            "cgroup": counters,
        }
        (self.directory / f"snapshot-{os.getpid()}.json").write_text(json.dumps(snapshot) + "\n")
        os.kill(os.getpid(), signal.SIGUSR2)

    @pytest.hookimpl(optionalhook=True)
    def pytest_configure_node(self, node: Any) -> None:
        node.workerinput["ci_leg_deadline"] = self.deadline

    def pytest_unconfigure(self) -> None:
        self.timer.cancel()
        self.timer.join()
        faulthandler.unregister(signal.SIGUSR2)
        self.stack.close()


def pytest_configure(config: pytest.Config) -> None:
    seconds = os.environ.get("CI_LEG_CAPTURE_SECONDS")
    if seconds is None:
        return
    worker = getattr(config, "workerinput", {})
    deadline = worker.get("ci_leg_deadline")
    if deadline is None:
        deadline = time.monotonic() + float(seconds)
    config.pluginmanager.register(
        LegEvidence(Path(os.environ["CI_LEG_EVIDENCE"]), deadline, worker.get("workerid", "controller")),
        "ci-leg-evidence",
    )
