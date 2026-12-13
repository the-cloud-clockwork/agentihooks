import faulthandler
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from _pytest.faulthandler import fault_handler_stderr_fd_key


def append_completed(path: Path, nodeid: str, seconds: float, cpu_seconds: float) -> None:
    with path.open("a") as stream:
        stream.write(json.dumps({"nodeid": nodeid, "seconds": seconds, "cpu_seconds": cpu_seconds}) + "\n")
        stream.flush()


__all__ = ["append_completed", "pytest_configure", "pytest_configure_node"]


class LegEvidence:
    def __init__(self, directory: Path, deadline: float, role: str) -> None:
        self.directory = directory
        self.deadline = deadline
        directory.mkdir(parents=True, exist_ok=True)
        self.stack = (directory / f"stacks-{os.getpid()}.txt").open("w")
        faulthandler.register(signal.SIGUSR2, file=self.stack, all_threads=True)
        self.process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "scripts.ci_leg_evidence",
                str(directory),
                str(deadline),
                role,
                str(os.getpid()),
                str(time.monotonic()),
            ]
        )

    @staticmethod
    def capture(directory: Path, deadline: float, role: str, pid: int, started: float) -> None:
        time.sleep(max(0.0, deadline - time.monotonic()))
        cgroup = Path("/sys/fs/cgroup")
        counters = {
            name: (cgroup / name).read_text()
            for name in ("cpu.stat", "cpu.pressure", "memory.pressure", "io.pressure")
            if (cgroup / name).is_file()
        }
        snapshot = {
            "pid": pid,
            "role": role,
            "deadline": deadline,
            "elapsed": time.monotonic() - started,
            "captured_at": time.monotonic(),
            "cgroup": counters,
        }
        (directory / f"snapshot-{pid}.json").write_text(json.dumps(snapshot) + "\n")
        os.kill(pid, signal.SIGUSR2)

    def close(self) -> None:
        self.process.terminate()
        self.process.wait(timeout=10)
        faulthandler.unregister(signal.SIGUSR2)
        self.stack.close()


STATE = pytest.StashKey[LegEvidence]()


@pytest.hookimpl(optionalhook=True)
def pytest_configure_node(node: Any) -> None:
    if STATE in node.config.stash:
        node.workerinput["ci_leg_deadline"] = node.config.stash[STATE].deadline


@pytest.hookimpl(trylast=True)
def pytest_configure(config: pytest.Config) -> None:
    directory = os.environ.get("CI_LEG_EVIDENCE")
    if directory is not None and fault_handler_stderr_fd_key in config.stash:
        output = Path(directory)
        output.mkdir(parents=True, exist_ok=True)
        with (output / f"native-timeout-{os.getpid()}.txt").open("w") as dump:
            os.dup2(dump.fileno(), config.stash[fault_handler_stderr_fd_key])
    absolute = os.environ.get("CI_LEG_CAPTURE_DEADLINE")
    if absolute is None:
        return
    worker = getattr(config, "workerinput", {})
    deadline = worker.get("ci_leg_deadline")
    if deadline is None:
        deadline = float(absolute)
    evidence = LegEvidence(Path(os.environ["CI_LEG_EVIDENCE"]), deadline, worker.get("workerid", "controller"))
    config.stash[STATE] = evidence
    config.add_cleanup(evidence.close)


if __name__ == "__main__":
    LegEvidence.capture(Path(sys.argv[1]), float(sys.argv[2]), sys.argv[3], int(sys.argv[4]), float(sys.argv[5]))
