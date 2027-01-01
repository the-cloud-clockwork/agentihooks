import faulthandler
import importlib
import json
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Generator
from pathlib import Path
from typing import Any

import pytest
from _pytest.faulthandler import fault_handler_stderr_fd_key


def append_completed(path: Path, nodeid: str, seconds: float, cpu_seconds: float, limit: float | None) -> None:
    with path.open("a") as stream:
        row = {"nodeid": nodeid, "seconds": seconds, "cpu_seconds": cpu_seconds, "limit": limit}
        stream.write(json.dumps(row) + "\n")
        stream.flush()


__all__ = [
    "append_completed",
    "pytest_configure",
    "pytest_configure_node",
    "pytest_fixture_setup",
    "pytest_handlecrashitem",
    "pytest_testnodedown",
    "pytest_timeout_set_timer",
]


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
EXIT = os._exit


def timeout_report(worker: dict[str, Any]) -> Path:
    return Path(os.environ["CI_LEG_EVIDENCE"]) / f"timeout-{worker['testrunuid']}-{worker['workerid']}.txt"


def timeout_label(nodeid: str) -> str:
    return f"Timeout: {nodeid} ran past its"


def drop_queued(sched: Any, nodeid: str) -> None:
    """Take a test out of a scope scheduler's queue, and its work unit too once no test of it is left to run."""
    queue = getattr(sched, "workqueue", {})
    for scope, unit in list(queue.items()):
        if nodeid in unit:
            del unit[nodeid]
            if all(unit.values()):
                del queue[scope]


def end_timed_out_worker(item: pytest.Item, settings: Any, report: Path) -> None:
    """Write what pytest-timeout prints to the report, since a worker's standard output is thrown away."""
    try:
        capture = item.config.pluginmanager.get_plugin("capturemanager")
        if capture is not None:
            capture.suspend_global_capture()
        report.parent.mkdir(parents=True, exist_ok=True)
        with report.open("w") as stream:
            stream.write(f"{timeout_label(item.nodeid)} {settings.timeout:g} second limit\n")
            stream.flush()
            os.dup2(stream.fileno(), 1)
    finally:
        replaced = os._exit
        setattr(os, "_exit", EXIT)
        try:
            try:
                scope = vars(item.config).get("_ci_test_processes")
                if scope is not None:
                    scope.end()
            finally:
                importlib.import_module("pytest_timeout").timeout_timer(item, settings)
        finally:
            setattr(os, "_exit", replaced)


@pytest.hookimpl(tryfirst=True, optionalhook=True)
def pytest_timeout_set_timer(item: pytest.Item, settings: Any) -> bool | None:
    worker = getattr(item.config, "workerinput", None)
    if worker is None or settings.method != "thread" or "CI_LEG_EVIDENCE" not in os.environ:
        return None
    from scripts.ci_test_processes import TestProcesses

    scope = TestProcesses()
    setattr(item.config, "_ci_test_processes", scope)
    timer = threading.Timer(settings.timeout, end_timed_out_worker, (item, settings, timeout_report(worker)))

    def cancel() -> None:
        timer.cancel()
        timer.join()
        if vars(item.config).get("_ci_test_processes") is scope:
            delattr(item.config, "_ci_test_processes")

    setattr(item, "cancel_timeout", cancel)
    timer.start()
    return True


@pytest.hookimpl(hookwrapper=True)
def pytest_fixture_setup(
    fixturedef: pytest.FixtureDef[Any], request: pytest.FixtureRequest
) -> Generator[None, None, None]:
    from scripts.ci_test_processes import TestProcesses

    scope = vars(request.config).get("_ci_test_processes")
    if not isinstance(scope, TestProcesses) or fixturedef.scope == "function":
        yield
        return
    before = scope.children()
    try:
        yield
    finally:
        scope.protect_shared(before)


@pytest.hookimpl(optionalhook=True)
def pytest_testnodedown(node: Any, error: object) -> None:
    if not error or "CI_LEG_EVIDENCE" not in os.environ:
        return
    report = timeout_report(node.workerinput)
    terminal = node.config.pluginmanager.get_plugin("terminalreporter")
    if terminal is not None and report.is_file():
        terminal.write_line(report.read_text(errors="replace"))


@pytest.hookimpl(optionalhook=True)
def pytest_handlecrashitem(crashitem: str, report: Any, sched: Any) -> None:
    if "CI_LEG_EVIDENCE" not in os.environ:
        return
    written = timeout_report(report.node.workerinput)
    if not written.is_file():
        return
    first, _, stacks = written.read_text(errors="replace").partition("\n")
    if first.startswith(timeout_label(crashitem)) and "+ Timeout +" in stacks:
        setattr(report, "longrepr", first)
        sched.config.failures_db.set_test_reruns(crashitem, 0)
        report.outcome = "failed"
        drop_queued(sched, crashitem)


@pytest.hookimpl(optionalhook=True)
def pytest_configure_node(node: Any) -> None:
    if STATE in node.config.stash:
        node.workerinput["ci_leg_deadline"] = node.config.stash[STATE].deadline


@pytest.hookimpl(trylast=True)
def pytest_configure(config: pytest.Config) -> None:
    directory = os.environ.get("CI_LEG_EVIDENCE")
    if directory is not None and getattr(config, "workerinput", None) is not None:
        from scripts.ci_test_processes import adopt_orphans

        config.add_cleanup(adopt_orphans())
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
