"""A mutant whose test spins is ended by the processor time of that test, and its hang is not waited for twice."""

import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.ci_mutation import timeouts

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
KILLER, OTHER = "tests/test_sample.py::killer", "tests/test_sample.py::other"
PASSED, FAILED, REACHED, ENDED = 0, 1, 24, -24
GRADE = """
import json, math, os, resource, subprocess, sys, time
from pathlib import Path
from types import SimpleNamespace

from mutmut.threading.timeout import register_timeout

from scripts.ci_mutation import selection, timeouts
from scripts.ci_mutation.killers import KillMemory

FUNCTION, NAME = "scripts.sample.x_f", "scripts.sample.x_f__mutmut_1"
bodies, recorded, killer = json.loads(sys.argv[1])
timeouts.SPIN_SECONDS, timeouts.POLL_SECONDS = 0.3, 0.05
limits = []


def run(body):
    if body == "spin":
        while True:
            pass
    if body == "spin in children":
        while True:
            subprocess.run([sys.executable, "-I", "-c", "sum(range(2_000_000))"], check=True)
    if body == "wait, then fail":
        time.sleep(1.5)
        return 1
    if body == "work, then pass":
        while time.process_time() < 0.8:
            pass
    if body == "reach the limit":
        os._exit(24)
    return int(body == "fail")


class PytestRunner:
    def execute_pytest(self, params, **kwargs):
        for test in params:
            for plugin in kwargs.get("plugins", []):
                if hasattr(plugin, "pytest_runtest_logstart"):
                    plugin.pytest_runtest_logstart(nodeid=test)
            if run(bodies[test]):
                return 1
        return 0

    def run_tests(self, *, mutant_name, tests):
        return self.execute_pytest(list(tests))


def limit(*, pid, timeout_s):
    limits.append(timeout_s)
    register_timeout(pid=pid, timeout_s=timeout_s)


engine = SimpleNamespace(
    PytestRunner=PytestRunner,
    mutmut=SimpleNamespace(tests_by_mangled_function_name={FUNCTION: set(bodies)}, duration_by_test=recorded),
    mangled_name_from_mutant_name=lambda name: FUNCTION,
    status_by_exit_code={0: "survived", 1: "killed", 24: "timeout", -24: "timeout"},
    Config=SimpleNamespace(get=lambda: SimpleNamespace(timeout_constant=0.5, timeout_multiplier=15.0)),
    register_timeout=limit,
    ceil=math.ceil,
    process_time=time.process_time,
    resource=resource,
    BadTestExecutionCommandsException=RuntimeError,
)
memory = KillMemory(Path("killers").absolute())
memory.folder.mkdir()
memory._path(NAME).write_text(killer)
data = timeouts.SourceFileMutationData(path="scripts/sample.py")
data.save = lambda: None
run_tests, execute_pytest, started = PytestRunner.run_tests, PytestRunner.execute_pytest, time.monotonic()
with timeouts.retry_timeouts(engine, memory, 0, run_tests, selection.run_unit) as retry:
    engine.os = selection.forked_children(retry)
    pid = engine.os.fork()
    if pid == 0:
        os.environ["MUTANT_UNDER_TEST"] = NAME
        os._exit(selection.run_unit(run_tests, PytestRunner(), NAME, list(bodies), list(bodies), memory, engine))
    limit(pid=pid, timeout_s=(sum(recorded.values()) + 0.5) * 15.0)
    data.register_pid(pid=pid, key=NAME)
    status = os.waitstatus_to_exitcode(engine.os.wait()[1])
assert PytestRunner.execute_pytest is execute_pytest
print(json.dumps([status, time.monotonic() - started, limits]))
"""


def graded(folder: Path, bodies: tuple[str, str], recorded: tuple[float, float]) -> tuple[int, float, list[float]]:
    """The exit status of the mutant, the seconds it took and the limit of each attempt."""
    tests = (KILLER, OTHER)
    mutant = json.dumps([dict(zip(tests, bodies, strict=True)), dict(zip(tests, recorded, strict=True)), KILLER])
    program = subprocess.run(
        [sys.executable, "-c", GRADE, mutant],
        cwd=folder,
        env={**os.environ, "PYTHONPATH": str(ROOT)},
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert program.returncode == 0, program.stderr
    status, seconds, limits = json.loads(program.stdout.splitlines()[-1])
    return status, seconds, limits


@pytest.mark.feature("mutation-spinning-test-ended")
@pytest.mark.parametrize("body", ["spin", "spin in children"])
def test_an_endless_loop_is_a_timeout_long_before_the_limit_of_its_function(tmp_path: Path, body: str) -> None:
    status, seconds, limits = graded(tmp_path, (body, body), (0.01, 0.01))
    assert (status, len(limits)) == (ENDED, 2)
    assert seconds < 5 < limits[0], f"planted endless loop ended after {seconds:.1f} s"


@pytest.mark.feature("mutation-spinning-test-ended")
def test_a_killer_that_spins_leaves_the_kill_to_the_other_test(tmp_path: Path) -> None:
    status, seconds, _ = graded(tmp_path, ("spin", "fail"), (0.01, 0.01))
    assert status == FAILED
    assert seconds < 5, f"planted endless loop ended after {seconds:.1f} s"


@pytest.mark.feature("mutation-spinning-test-ended")
def test_a_slow_test_that_waits_keeps_its_kill(tmp_path: Path) -> None:
    status, seconds, limits = graded(tmp_path, ("wait, then fail", "pass"), (0.01, 0.01))
    assert (status, len(limits)) == (FAILED, 1)
    assert seconds >= 1.5


@pytest.mark.feature("mutation-spinning-test-ended")
def test_a_test_that_works_within_its_recorded_time_keeps_its_result(tmp_path: Path) -> None:
    status, _, limits = graded(tmp_path, ("work, then pass", "pass"), (0.2, 0.01))
    assert (status, len(limits)) == (PASSED, 1)


@pytest.mark.feature("mutation-spinning-test-ended")
def test_a_hang_the_retry_would_meet_again_is_not_run_twice(tmp_path: Path) -> None:
    status, _, limits = graded(tmp_path, ("pass", "reach the limit"), (0.01, 0.01))
    assert (status, len(limits)) == (REACHED, 1)


@pytest.mark.feature("mutation-spinning-test-ended")
@pytest.mark.parametrize(
    "recorded,expected",
    [((100.0, 1.0), 130.0), ((100.0, 10.0), 157.5), ((0.5, 1.0), 30.0)],
    ids=["floor", "rest", "full"],
)
def test_the_retry_is_limited_by_the_tests_it_still_runs(
    tmp_path: Path, recorded: tuple[float, float], expected: float
) -> None:
    status, _, limits = graded(tmp_path, ("reach the limit", "fail"), recorded)
    assert status == FAILED
    assert limits == [(sum(recorded) + 0.5) * 15.0, expected]


@pytest.mark.feature("mutation-spinning-test-ended")
def test_the_watch_reads_no_process_that_is_not_its_child() -> None:
    assert timeouts.used_seconds(os.getppid()) is None
    assert timeouts.used_seconds(2**30) is None


@pytest.mark.feature("mutation-spinning-test-ended")
def test_a_child_that_ended_gets_no_signal_even_when_its_number_belongs_to_another(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    child, other = (subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE) for _ in range(2))
    gone, kill = threading.Event(), os.kill
    failed: list[object] = []

    def used(_pid: int) -> float:
        gone.wait(30)
        return 1000.0

    def reused(pid: int, sent: int) -> None:
        kill(other.pid if pid == child.pid else pid, sent)

    monkeypatch.setattr(timeouts, "used_seconds", used)
    monkeypatch.setattr(threading, "excepthook", failed.append)
    watch = timeouts.SpinWatch(SimpleNamespace())
    timeouts.RUNNING.pack_into(watch.page, 0, 1.0, 7)
    before = set(threading.enumerate())
    try:
        watch.follow(child.pid)
        watchers = [thread for thread in threading.enumerate() if thread not in before]
        child.kill()
        child.wait()
        monkeypatch.setattr(os, "kill", reused)
        gone.set()
        for watcher in watchers:
            watcher.join(30)
        assert (len(watchers), failed) == (1, [])
        with pytest.raises(subprocess.TimeoutExpired):
            other.wait(0.5)
    finally:
        monkeypatch.undo()
        other.kill()
        other.wait()


@pytest.mark.feature("mutation-spinning-test-ended")
def test_a_child_that_is_gone_before_the_watch_starts_is_not_watched() -> None:
    child = subprocess.Popen([sys.executable, "-c", ""])
    child.wait()
    watch = timeouts.SpinWatch(SimpleNamespace())
    before = threading.active_count()

    watch.follow(child.pid)

    assert threading.active_count() == before
    assert watch.running(child.pid) == 0


@pytest.mark.feature("mutation-spinning-test-ended")
@pytest.mark.parametrize("under_test,watched", [("stats", False), ("", False), ("scripts.a.x_f__mutmut_1", True)])
def test_only_the_tests_of_a_mutant_are_watched(
    monkeypatch: pytest.MonkeyPatch, under_test: str, watched: bool
) -> None:
    monkeypatch.setenv("MUTANT_UNDER_TEST", under_test)
    seen: list[object] = []

    def execute_pytest(runner: object, params: list[str], *, plugins: list[object]) -> int:
        seen.extend(plugins)
        return len(params)

    watch = timeouts.SpinWatch(SimpleNamespace())
    assert watch.wrap(execute_pytest)(None, [KILLER, OTHER], plugins=["first"]) == 2
    assert seen[0] == "first"
    assert [hasattr(plugin, "pytest_runtest_logstart") for plugin in seen[1:]] == [True] * watched
