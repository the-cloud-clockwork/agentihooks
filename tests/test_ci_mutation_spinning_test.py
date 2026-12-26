"""A mutant whose test spins is ended by the processor time of that test, and its hang is not waited for twice."""

import os
import resource
import subprocess
import sys
import time
from collections.abc import Callable, Iterable, Iterator
from math import ceil
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from mutmut.threading.timeout import register_timeout

from scripts.ci_mutation import selection, timeouts
from scripts.ci_mutation.killers import KillMemory

pytestmark = pytest.mark.unit

FUNCTION = "scripts.sample.x_f"
MUTANT = f"{FUNCTION}__mutmut_1"
KILLER, OTHER = "tests/test_sample.py::killer", "tests/test_sample.py::other"
PASSED, FAILED, TIMEOUT = 0, 1, -24
Body = Callable[[], int]


def spins() -> int:
    while True:
        pass


def spins_in_its_children() -> int:
    while True:
        subprocess.run([sys.executable, "-I", "-c", "sum(range(2_000_000))"], check=True)


def reaches_the_limit() -> int:
    os._exit(24)


def fails() -> int:
    return FAILED


def passes() -> int:
    return PASSED


def waits_and_fails() -> int:
    time.sleep(1.5)
    return FAILED


def works_and_passes() -> int:
    until = time.process_time() + 0.6
    while time.process_time() < until:
        pass
    return PASSED


class Mutant:
    """One mutant graded in real child processes, as the engine forks, limits and waits for them."""

    def __init__(self, folder: Path, bodies: dict[str, Body], recorded: dict[str, float]) -> None:
        self.limits: list[float] = []
        self.data = timeouts.SourceFileMutationData(path="scripts/sample.py")
        self.memory = KillMemory(folder)
        folder.mkdir()
        self.memory._path(MUTANT).write_text(KILLER)

        class Runner:
            def execute_pytest(self, params: list[str], **kwargs: Any) -> int:
                for test in params:
                    for plugin in kwargs.get("plugins", []):
                        if start := getattr(plugin, "pytest_runtest_logstart", None):
                            start(nodeid=test, location=("", None, ""))
                    if status := bodies[test]():
                        return status
                return PASSED

            def run_tests(self, *, mutant_name: str | None, tests: Iterable[str]) -> int:
                return self.execute_pytest(list(tests))

        self.engine = SimpleNamespace(
            PytestRunner=Runner,
            mutmut=SimpleNamespace(
                tests_by_mangled_function_name={FUNCTION: set(bodies)}, duration_by_test=dict(recorded)
            ),
            mangled_name_from_mutant_name=lambda key: key.partition("__mutmut_")[0],
            status_by_exit_code={PASSED: "survived", FAILED: "killed", 24: "timeout", TIMEOUT: "timeout"},
            Config=SimpleNamespace(get=lambda: SimpleNamespace(timeout_constant=0.5, timeout_multiplier=15.0)),
            register_timeout=self.limit,
            ceil=ceil,
            process_time=time.process_time,
            resource=resource,
            BadTestExecutionCommandsException=RuntimeError,
        )

    def limit(self, *, pid: int, timeout_s: float) -> None:
        self.limits.append(timeout_s)
        register_timeout(pid=pid, timeout_s=timeout_s)

    def grade(self) -> tuple[int, float]:
        engine: Any = self.engine
        tests = sorted(engine.mutmut.duration_by_test, key=lambda test: test != KILLER)
        run_tests = engine.PytestRunner.run_tests
        started = time.monotonic()
        with timeouts.retry_timeouts(engine, self.memory, 0, run_tests, selection.run_unit) as retry:
            engine.os = selection.forked_children(retry)
            pid = engine.os.fork()
            if pid == 0:
                status = 70
                try:
                    status = selection.run_unit(
                        run_tests, engine.PytestRunner(), MUTANT, tests, tests, self.memory, engine
                    )
                finally:
                    os._exit(status)
            self.limit(pid=pid, timeout_s=(sum(engine.mutmut.duration_by_test.values()) + 0.5) * 15.0)
            self.data.register_pid(pid=pid, key=MUTANT)
            _, status = engine.os.wait()
        return os.waitstatus_to_exitcode(status), time.monotonic() - started


@pytest.fixture(autouse=True)
def short_floor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(timeouts, "SPIN_SECONDS", 0.3, raising=False)
    monkeypatch.setattr(timeouts, "POLL_SECONDS", 0.05, raising=False)
    yield


@pytest.mark.feature("mutation-spinning-test-ended")
@pytest.mark.parametrize("body", [spins, spins_in_its_children])
def test_an_endless_loop_is_a_timeout_long_before_the_limit_of_its_function(tmp_path: Path, body: Body) -> None:
    mutant = Mutant(tmp_path / "killers", {KILLER: body, OTHER: body}, {KILLER: 0.01, OTHER: 0.01})
    status, seconds = mutant.grade()
    print(f"planted endless loop: {status} after {seconds:.2f} s, limits {mutant.limits}")
    assert status == TIMEOUT
    assert len(mutant.limits) == 2
    assert seconds < 5 < mutant.limits[0]


@pytest.mark.feature("mutation-spinning-test-ended")
def test_a_killer_that_spins_leaves_the_kill_to_the_other_test(tmp_path: Path) -> None:
    mutant = Mutant(tmp_path / "killers", {KILLER: spins, OTHER: fails}, {KILLER: 0.01, OTHER: 0.01})
    status, seconds = mutant.grade()
    assert status == FAILED
    assert seconds < 5


@pytest.mark.feature("mutation-spinning-test-ended")
def test_a_slow_test_that_waits_keeps_its_kill(tmp_path: Path) -> None:
    mutant = Mutant(tmp_path / "killers", {KILLER: waits_and_fails, OTHER: passes}, {KILLER: 0.01, OTHER: 0.01})
    status, seconds = mutant.grade()
    assert status == FAILED
    assert seconds >= 1.5
    assert len(mutant.limits) == 1


@pytest.mark.feature("mutation-spinning-test-ended")
def test_a_test_that_works_within_its_recorded_time_keeps_its_result(tmp_path: Path) -> None:
    mutant = Mutant(tmp_path / "killers", {KILLER: works_and_passes, OTHER: passes}, {KILLER: 0.2, OTHER: 0.01})
    assert mutant.grade()[0] == PASSED
    assert len(mutant.limits) == 1


@pytest.mark.feature("mutation-spinning-test-ended")
def test_a_hang_the_retry_would_meet_again_is_not_run_twice(tmp_path: Path) -> None:
    mutant = Mutant(tmp_path / "killers", {KILLER: passes, OTHER: reaches_the_limit}, {KILLER: 0.01, OTHER: 0.01})
    assert mutant.grade()[0] == 24
    assert len(mutant.limits) == 1


@pytest.mark.feature("mutation-spinning-test-ended")
@pytest.mark.parametrize(
    "killer,other,expected",
    [(100.0, 1.0, 130.0), (100.0, 10.0, 157.5), (0.5, 1.0, 30.0)],
    ids=["floor", "rest", "full"],
)
def test_the_retry_is_limited_by_the_tests_it_still_runs(
    tmp_path: Path, killer: float, other: float, expected: float
) -> None:
    mutant = Mutant(tmp_path / "killers", {KILLER: reaches_the_limit, OTHER: fails}, {KILLER: killer, OTHER: other})
    assert mutant.grade()[0] == FAILED
    assert mutant.limits == [(killer + other + 0.5) * 15.0, expected]


@pytest.mark.feature("mutation-spinning-test-ended")
def test_the_watch_reads_no_process_that_is_not_its_child() -> None:
    assert timeouts.used_seconds(os.getppid()) == 0.0
    assert timeouts.used_seconds(2**30) == 0.0
