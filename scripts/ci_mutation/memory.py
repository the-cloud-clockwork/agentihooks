import os
import resource
import sys
from collections.abc import Callable
from types import TracebackType
from typing import Any, cast

MEMORY_EXIT = 38


RESIDENT_BYTES: int | None = 1024 * 1024**2
RESIDENT_INTERVAL = 0.2


def signal_process(pid: int, sig: int) -> None:
    import signal

    descriptor = os.pidfd_open(pid)
    try:
        signal.pidfd_send_signal(descriptor, sig)
    finally:
        os.close(descriptor)


def wait_for_exits(descriptors: list[int]) -> None:
    import select
    from math import ceil
    from time import monotonic

    poll = select.poll()
    pending = set(descriptors)
    for descriptor in pending:
        poll.register(descriptor, select.POLLIN)
    deadline = monotonic() + RESIDENT_INTERVAL
    while pending and (remaining := deadline - monotonic()) > 0:
        for descriptor, _ in poll.poll(ceil(remaining * 1000)):
            poll.unregister(descriptor)
            pending.discard(descriptor)


def process_exited(descriptor: int) -> bool:
    import select

    poll = select.poll()
    poll.register(descriptor, select.POLLIN)
    return bool(poll.poll(0))


def process_children(pid: int) -> set[int]:
    from pathlib import Path

    children: set[int] = set()
    try:
        tasks = list((Path("/proc") / str(pid) / "task").iterdir())
    except (FileNotFoundError, ProcessLookupError):
        return children
    for task in tasks:
        try:
            children.update(int(child) for child in (task / "children").read_text().split())
        except (FileNotFoundError, ProcessLookupError):
            continue
    return children


class ResidentWatch:
    def __init__(self, amount: int | None) -> None:
        import select
        from time import monotonic

        if amount is not None and amount <= 0:
            raise ValueError("Resident memory allowance must be positive")
        self.amount = amount
        self.members: dict[int, dict[int, int]] = {}
        self.exhausted: set[int] = set()
        self.peaks: dict[int, int] = {}
        self.poll = select.poll()
        self.next_sample = monotonic()
        self.page_size = os.sysconf("SC_PAGE_SIZE")

    def add(self, pid: int) -> None:
        import select

        descriptor = os.pidfd_open(pid)
        self.members[pid] = {pid: descriptor}
        self.peaks[pid] = 0
        self.poll.register(descriptor, select.POLLIN)

    def resident_bytes(self, root: int) -> int:
        from pathlib import Path

        members = self.members[root]
        pending = list(members)
        total = 0
        for pid in pending:
            descriptor = members[pid]
            if process_exited(descriptor):
                continue
            for child in process_children(pid) - members.keys():
                try:
                    members[child] = os.pidfd_open(child)
                except ProcessLookupError:
                    continue
                pending.append(child)
            try:
                pages = (Path("/proc") / str(pid) / "statm").read_text().split()
            except (FileNotFoundError, ProcessLookupError):
                continue
            total += int(pages[1]) * self.page_size
        for pid, descriptor in list(members.items()):
            if pid != root and process_exited(descriptor):
                os.close(members.pop(pid))
        return total

    def sample(self) -> None:
        from time import monotonic

        now = monotonic()
        if now < self.next_sample:
            return
        self.next_sample = now + RESIDENT_INTERVAL
        for root in self.members:
            resident = self.resident_bytes(root)
            self.peaks[root] = max(resident, self.peaks[root])
            if self.amount is not None and resident > self.amount:
                self.exhausted.add(root)
                self.kill(root, 9)

    def pause(self) -> None:
        from math import ceil
        from time import monotonic

        self.poll.poll(max(0, ceil((self.next_sample - monotonic()) * 1000)))

    def kill(self, root: int, sig: int) -> None:
        import signal

        for descriptor in reversed(list(self.members.get(root, {}).values())):
            try:
                signal.pidfd_send_signal(descriptor, sig)
            except ProcessLookupError:
                continue

    def finish(self, root: int) -> bool:
        exhausted = root in self.exhausted
        if root in self.members:
            self.kill(root, 9)
            members = self.members.pop(root)
            wait_for_exits(list(members.values()))
            self.poll.unregister(members[root])
            for descriptor in members.values():
                os.close(descriptor)
        self.exhausted.discard(root)
        return exhausted

    def close(self) -> None:
        for root, members in self.members.items():
            self.poll.unregister(members[root])
            for descriptor in members.values():
                os.close(descriptor)
        self.members.clear()


def is_memory_error(error: BaseException) -> bool:
    pending = [error]
    seen: set[int] = set()
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, MemoryError):
            return True
        pending.extend(part for part in (current.__cause__, current.__context__) if part is not None)
        if isinstance(current, BaseExceptionGroup):
            pending.extend(cast(BaseExceptionGroup[BaseException], current).exceptions)
    return False


def limit_process(amount: int) -> None:
    if amount <= 0:
        raise ValueError("Memory allowance must be positive")
    existing = resource.getrlimit(resource.RLIMIT_AS)
    allowed = min(part for part in (amount, *existing) if part != resource.RLIM_INFINITY)
    previous = sys.excepthook

    def uncaught(kind: type[BaseException], value: BaseException, traceback: TracebackType | None) -> None:
        if is_memory_error(value):
            os._exit(MEMORY_EXIT)
        previous(kind, value, traceback)

    sys.excepthook = uncaught
    resource.setrlimit(resource.RLIMIT_AS, (allowed, allowed))


class MemoryFailures:
    def __init__(self) -> None:
        import pytest

        pytest.hookimpl(tryfirst=True)(type(self).report)
        vars(self).update(
            pytest_runtest_makereport=self.report,
            pytest_exception_interact=self.report,
            pytest_internalerror=self.end,
        )

    @staticmethod
    def end(excinfo: Any) -> None:
        if excinfo is not None and is_memory_error(excinfo.value):
            os._exit(MEMORY_EXIT)

    def report(self, call: Any) -> None:
        self.end(call.excinfo)


def watch_memory_errors(execute_pytest: Callable[..., int]) -> Callable[..., int]:
    def execute(runner: Any, params: list[str], **kwargs: Any) -> int:
        kwargs["plugins"] = [*kwargs.get("plugins", []), MemoryFailures()]
        return execute_pytest(runner, params, **kwargs)

    return execute
