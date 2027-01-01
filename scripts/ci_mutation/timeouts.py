import hashlib
import json
import mmap
import os
import signal
import struct
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager, suppress
from pathlib import Path
from threading import Thread
from typing import Any

from mutmut.mutation.data import SourceFileMutationData

from scripts.ci_mutation.killers import KillMemory
from scripts.ci_mutation.memory import MEMORY_EXIT, watch_memory_errors
from scripts.ci_mutation.mutant_shards import shard_tests

SPIN_SECONDS = 30.0
POLL_SECONDS = 1.0
RETRY_SECONDS = 130.0
RUNNING = struct.Struct("dQ")


def process_memory() -> dict[str, int]:
    fields = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines())
    return {
        "virtual_bytes": int(fields["VmPeak"].split()[0]) * 1024,
        "resident_bytes": int(fields["VmHWM"].split()[0]) * 1024,
    }


def record_memory(name: str | None, output: Path) -> None:
    record = {"name": name, **process_memory()}
    with output.open("a") as stream:
        stream.write(json.dumps(record) + "\n")


def node_number(test: str) -> int:
    return int.from_bytes(hashlib.blake2b(test.encode(), digest_size=RUNNING.size - 8).digest())


def used_seconds(pid: int) -> float | None:
    """The processor seconds of a child of this process and of the children it waited for, or None for any other."""
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()
    except OSError:
        return None
    return sum(map(int, fields[11:15])) / os.sysconf("SC_CLK_TCK") if int(fields[1]) == os.getpid() else None


class SpinWatch:
    """Ends a mutant whose running test used far more processor time than recorded.

    The mutant notes each test it starts in memory it shares with the engine, which reads the time from outside: a
    thread or an alarm inside the mutant would change what its tests see. A test that only waits is left to the limit
    of its function."""

    def __init__(self, engine: Any) -> None:
        self.engine = engine
        self.page = mmap.mmap(-1, RUNNING.size)
        self.pages: dict[int, mmap.mmap] = {}

    def follow(self, pid: int) -> None:
        page = self.pages[pid] = self.page
        self.page = mmap.mmap(-1, RUNNING.size)
        Thread(target=self.end_when_spinning, args=(pid, page), daemon=True).start()

    def wrap(self, execute_pytest: Callable[..., int]) -> Callable[..., int]:
        def execute_watched(runner: object, params: list[str], **kwargs: Any) -> int:
            if "__mutmut_" in os.environ.get("MUTANT_UNDER_TEST", ""):
                notes = type("SpinNotes", (), {"pytest_runtest_logstart": staticmethod(self.note)})()
                kwargs["plugins"] = [*kwargs.get("plugins", []), notes]
            return execute_pytest(runner, params, **kwargs)

        return execute_watched

    def note(self, nodeid: str) -> None:
        recorded = self.engine.mutmut.duration_by_test.get(nodeid, 0.0)
        allowed = max(SPIN_SECONDS, recorded * self.engine.Config.get().timeout_multiplier)
        RUNNING.pack_into(self.page, 0, sum(os.times()[:4]) + allowed, node_number(nodeid))

    def running(self, pid: int) -> int:
        """The number of the test the ended mutant ran last, or 0 when it started none."""
        return int(RUNNING.unpack_from(self.pages.pop(pid))[1])

    def end_when_spinning(self, pid: int, page: mmap.mmap) -> None:
        with suppress(ProcessLookupError):
            child = os.pidfd_open(pid)
            try:
                while (used := used_seconds(pid)) is not None:
                    limit = RUNNING.unpack_from(page)[0]
                    if limit and used > limit:
                        signal.pidfd_send_signal(child, signal.SIGXCPU)
                        return
                    time.sleep(POLL_SECONDS)
            finally:
                os.close(child)


def record_resident_results(
    engine: Any, memory: KillMemory, register_result: Callable[..., None]
) -> Callable[..., None]:
    def recorded(self: SourceFileMutationData, *, pid: int, exit_code: int) -> None:
        peak = getattr(engine.os, "resident_peaks", {}).pop(pid, 0)
        if peak > 0:
            record = {"name": self.key_by_pid[pid], "resident_tree_bytes": peak}
            with (memory.folder.parent / "mutation-memory.jsonl").open("a") as stream:
                stream.write(json.dumps(record) + "\n")
        register_result(self, pid=pid, exit_code=exit_code)

    return recorded


@contextmanager
def retry_timeouts(
    engine: Any,
    memory: KillMemory,
    index: int,
    run_tests: Callable[..., int],
    run_unit: Callable[..., int],
) -> Generator[Callable[[int, int], int | None]]:
    register_pid = SourceFileMutationData.register_pid
    register_result = SourceFileMutationData.register_result
    stop_children = SourceFileMutationData.stop_children
    records: dict[int, tuple[str, str | None]] = {}
    watch = SpinWatch(engine)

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
        code = engine.os.waitstatus_to_exitcode(status)
        if code == MEMORY_EXIT or engine.status_by_exit_code.get(code) != "timeout" or killer is None:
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
    SourceFileMutationData.register_result = record_resident_results(engine, memory, register_result)
    SourceFileMutationData.stop_children = stop
    execute_pytest = engine.PytestRunner.execute_pytest
    engine.PytestRunner.execute_pytest = watch.wrap(watch_memory_errors(execute_pytest))
    previous_status = engine.status_by_exit_code.get(MEMORY_EXIT)
    engine.status_by_exit_code[MEMORY_EXIT] = "timeout"
    try:
        yield retry
    finally:
        if previous_status is None:
            engine.status_by_exit_code.pop(MEMORY_EXIT)
        else:
            engine.status_by_exit_code[MEMORY_EXIT] = previous_status
        engine.PytestRunner.execute_pytest = execute_pytest
        SourceFileMutationData.register_pid = register_pid
        SourceFileMutationData.register_result = register_result
        SourceFileMutationData.stop_children = stop_children
        for pid in engine.os.retries:
            engine.os.kill(pid, signal.SIGTERM)
