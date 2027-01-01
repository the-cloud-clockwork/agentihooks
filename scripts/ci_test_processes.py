import ctypes
import os
import signal
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Process:
    pid: int
    parent: int
    group: int
    session: int
    started: int


def read_process(pid: int) -> Process | None:
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()
        return Process(pid, int(fields[1]), int(fields[2]), int(fields[3]), int(fields[19]))
    except (OSError, ValueError, IndexError):
        return None


def snapshot() -> dict[int, Process]:
    result = {}
    for path in Path("/proc").iterdir():
        if path.name.isdecimal() and (process := read_process(int(path.name))) is not None:
            result[process.pid] = process
    return result


def descendants(processes: dict[int, Process], roots: set[int]) -> set[int]:
    found = set(roots)
    while added := {process.pid for process in processes.values() if process.parent in found} - found:
        found.update(added)
    return found - roots


def adopt_orphans() -> Callable[[], None]:
    library = ctypes.CDLL(None, use_errno=True)
    previous = ctypes.c_int()
    if library.prctl(37, ctypes.byref(previous), 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "read child subreaper")
    if library.prctl(36, 1, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "set child subreaper")

    def restore() -> None:
        if library.prctl(36, previous.value, 0, 0, 0) != 0:
            raise OSError(ctypes.get_errno(), "restore child subreaper")

    return restore


class TestProcesses:
    def __init__(self) -> None:
        self.worker = os.getpid()
        self.protected: set[Process] = set()
        self.protect_shared()

    def protect_shared(self, before: set[Process] | None = None) -> None:
        previous = {(process.pid, process.started) for process in before or set()}
        self.protected.update(process for process in self.children() if (process.pid, process.started) not in previous)

    def children(self) -> set[Process]:
        processes = snapshot()
        return {processes[pid] for pid in descendants(processes, {self.worker})}

    def targets(self, processes: dict[int, Process]) -> set[Process]:
        protected = {
            process.pid
            for process in self.protected
            if (current := processes.get(process.pid)) is not None and current.started == process.started
        }
        protected.update(descendants(processes, protected))
        owned = descendants(processes, {self.worker}) - protected
        groups = {process.group for pid in owned if (process := processes[pid]).group == pid}
        sessions = {process.session for pid in owned if (process := processes[pid]).session == pid}
        owned.update(
            process.pid for process in processes.values() if process.group in groups or process.session in sessions
        )
        return {processes[pid] for pid in owned - protected}

    def end(self) -> None:
        for _ in range(3):
            targets = self.targets(snapshot())
            if not targets:
                return
            for process in targets:
                try:
                    descriptor = os.pidfd_open(process.pid)
                except ProcessLookupError:
                    continue
                try:
                    if read_process(process.pid) == process:
                        signal.pidfd_send_signal(descriptor, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                finally:
                    os.close(descriptor)
