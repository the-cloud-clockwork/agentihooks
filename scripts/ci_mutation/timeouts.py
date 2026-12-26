import hashlib
import mmap
import os
import signal
import struct
from collections.abc import Callable, Generator
from contextlib import contextmanager, suppress
from pathlib import Path
from threading import Event, Thread
from typing import Any

from mutmut.mutation.data import SourceFileMutationData

from scripts.ci_mutation.killers import KillMemory
from scripts.ci_mutation.mutant_shards import shard_tests

SPIN_SECONDS = 30.0
POLL_SECONDS = 1.0
RETRY_SECONDS = 130.0
RUNNING = struct.Struct("dQ")


def node_number(test: str) -> int:
    return int.from_bytes(hashlib.blake2b(test.encode(), digest_size=RUNNING.size - 8).digest())


def used_seconds(pid: int) -> float:
    """The processor seconds of a child of this process and of the children it waited for, or 0 for any other."""
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()
    except OSError:
        return 0.0
    return sum(map(int, fields[11:15])) / os.sysconf("SC_CLK_TCK") if int(fields[1]) == os.getpid() else 0.0


class SpinWatch:
    """Ends a mutant whose running test used far more processor time than recorded.

    The mutant notes each test it starts in memory it shares with the engine, which reads the time from outside: a
    thread or an alarm inside the mutant would change what its tests see. A test that only waits is left to the limit
    of its function."""

    def __init__(self, engine: Any) -> None:
        self.engine = engine
        self.owner = os.getpid()
        self.page = mmap.mmap(-1, RUNNING.size)
        self.pages: dict[int, mmap.mmap] = {}

    def follow(self, pid: int) -> None:
        self.pages[pid] = self.page
        self.page = mmap.mmap(-1, RUNNING.size)

    def wrap(self, execute_pytest: Callable[..., int]) -> Callable[..., int]:
        def execute_watched(runner: object, params: list[str], **kwargs: Any) -> int:
            return execute_pytest(runner, params, **{**kwargs, "plugins": [*kwargs.get("plugins", []), self]})

        return execute_watched

    def pytest_runtest_logstart(self, nodeid: str) -> None:
        if os.getpid() == self.owner:
            return
        recorded = self.engine.mutmut.duration_by_test.get(nodeid, 0.0)
        allowed = max(SPIN_SECONDS, recorded * self.engine.Config.get().timeout_multiplier)
        RUNNING.pack_into(self.page, 0, sum(os.times()[:4]) + allowed, node_number(nodeid))

    def running(self, pid: int) -> int:
        """The number of the test the ended mutant ran last, or 0 when it started none."""
        return int(RUNNING.unpack_from(self.pages.pop(pid))[1])

    def look(self) -> None:
        for pid, page in list(self.pages.items()):
            limit = RUNNING.unpack_from(page)[0]
            if limit and used_seconds(pid) > limit:
                with suppress(ProcessLookupError):
                    os.kill(pid, signal.SIGXCPU)

    def run(self, ended: Event) -> None:
        while not ended.wait(POLL_SECONDS):
            self.look()


@contextmanager
def retry_timeouts(
    engine: Any,
    memory: KillMemory,
    index: int,
    run_tests: Callable[..., int],
    run_unit: Callable[..., int],
) -> Generator[Callable[[int, int], int | None]]:
    register_pid = SourceFileMutationData.register_pid
    stop_children = SourceFileMutationData.stop_children
    records: dict[int, tuple[str, str | None]] = {}
    watch, ended = SpinWatch(engine), Event()

    def remember(self: SourceFileMutationData, *, pid: int, key: str) -> None:
        watch.follow(pid)
        records[pid] = (key, memory.killer(key))
        register_pid(self, pid=pid, key=key)

    def stop(self: SourceFileMutationData) -> None:
        for pid in self.key_by_pid:
            engine.os.kill(pid, signal.SIGTERM)

    def retry(pid: int, status: int) -> int | None:
        name, killer = records.pop(pid)
        running = watch.running(pid)
        if engine.status_by_exit_code.get(engine.os.waitstatus_to_exitcode(status)) != "timeout" or killer is None:
            return None
        function = engine.mangled_name_from_mutant_name(name)
        tests = sorted(
            engine.mutmut.tests_by_mangled_function_name[function],
            key=lambda test: engine.mutmut.duration_by_test[test],
        )
        chosen = shard_tests(tests, name, index)
        if killer not in chosen or running not in (0, node_number(killer)):
            return None
        chosen = [test for test in chosen if test != killer]
        config = engine.Config.get()
        whole, rest = (
            (sum(engine.mutmut.duration_by_test[test] for test in some) + config.timeout_constant)
            * config.timeout_multiplier
            for some in (tests, chosen)
        )
        timeout = min(whole, max(rest, RETRY_SECONDS))
        replacement = engine.os.fork()
        if replacement == 0:
            engine.os.environ["MUTANT_UNDER_TEST"] = name
            limit = engine.ceil(timeout * 2 + engine.process_time())
            engine.resource.setrlimit(engine.resource.RLIMIT_CPU, (limit, limit + 1))
            result = run_unit(run_tests, engine.PytestRunner(), name, tests, chosen, memory, engine) if chosen else 33
            engine.os._exit(result)
        watch.follow(replacement)
        engine.register_timeout(pid=replacement, timeout_s=timeout)
        return replacement

    SourceFileMutationData.register_pid = remember
    SourceFileMutationData.stop_children = stop
    engine.PytestRunner.execute_pytest = watch.wrap(engine.PytestRunner.execute_pytest)
    Thread(target=watch.run, args=(ended,), name="mutation-spin-watch", daemon=True).start()
    try:
        yield retry
    finally:
        ended.set()
        SourceFileMutationData.register_pid = register_pid
        SourceFileMutationData.stop_children = stop_children
        for pid in engine.os.retries:
            engine.os.kill(pid, signal.SIGTERM)
