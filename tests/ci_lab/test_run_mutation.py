import contextlib
import gc
import json
import os
import shutil
import signal
import statistics
import subprocess
import sys
import time
import warnings
from collections.abc import Callable, Mapping
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any, cast

import pytest
from mutmut import configuration
from mutmut.mutation.pragma_handling import PragmaParseError

from scripts import ci_test_processes
from scripts.ci_lab import run_mutation
from scripts.ci_lab.run_mutation import Recorder, Row, WarmLoop
from scripts.ci_lab.units import Unit
from scripts.ci_mutation.killers import KillMemory
from scripts.ci_mutation.runner import run_gate
from scripts.ci_mutation.selection import LIGHT_BOOTSTRAP, bootstrapped, selected_mutant_names, selected_mutants
from scripts.ci_mutation.stats_cache import Batches
from tests.mutation_self_plant import plant
from tests.test_ci_mutation_stats import place_flake_ledger, stats_recorder_only

REPO = Path(__file__).resolve().parents[2]
OPTIONS = ["-q", "-p", "no:cacheprovider", "-o", "addopts="]
FUNCTION = "scripts.mutation_self_plant_sample.x_fee"
SAMPLE = "def fee(amount, rate):\n    return amount * rate + 1\n"
BOTH = SAMPLE + "\n\ndef tax(amount):\n    return amount - 2\n"
FIXED_COST_RATIO = 0.25
HOLDS_NO_TEST = "tests/test_holds_no_test.py"


class Exited(Exception):
    """Stands in for a child's process exit so the forked path runs inside the test."""


def exit_with(code: int) -> None:
    raise Exited(code)


def clock(*readings: float) -> Callable[[], float]:
    values = iter(readings)
    return lambda: next(values)


def sessions_in(trees: list[Path]) -> Callable[[Path, Callable[[], Any]], Any]:
    def under_test(tree: Path, session: Callable[[], Any]) -> Any:
        trees.append(tree)
        return session()

    return under_test


def fake_items(session: SimpleNamespace, failures: list[int], calls: list[tuple[str, str | None]]) -> list[Any]:
    def protocol(*, item: SimpleNamespace, nextitem: SimpleNamespace | None) -> None:
        calls.append((item.nodeid, nextitem.nodeid if nextitem else None))
        session.testsfailed += item.fails

    hook = SimpleNamespace(pytest_runtest_protocol=protocol)
    return [
        SimpleNamespace(nodeid=f"t{index}", fails=fails, config=SimpleNamespace(hook=hook))
        for index, fails in enumerate(failures)
    ]


def as_session(session: SimpleNamespace) -> pytest.Session:
    return cast(pytest.Session, session)


def report(nodeid: str, duration: float = 0.0, failed: bool = False) -> pytest.TestReport:
    return cast(pytest.TestReport, SimpleNamespace(nodeid=nodeid, duration=duration, failed=failed))


@pytest.mark.parametrize("bound", [True, False])
def test_install_serves_the_trampolines_a_light_main_that_records_stats_hits(bound: bool) -> None:
    trampoline = ModuleType(run_mutation.TRAMPOLINE)
    modules = {run_mutation.TRAMPOLINE: trampoline} if bound else {}
    run_mutation.HITS.clear()
    light = run_mutation.install(modules)
    assert modules[run_mutation.MAIN] is light
    assert light.__name__ == "mutmut.__main__"
    assert light.mangled_name_from_mutant_name("x_fee__mutmut_orig") == "x_fee"
    assert issubclass(light.MutmutProgrammaticFailException, Exception)
    light.record_trampoline_hit("scripts.sample.x_fee")
    if bound:
        trampoline.record_trampoline_hit("scripts.sample.x_rate")
    assert run_mutation.HITS == (
        {"scripts.sample.x_fee", "scripts.sample.x_rate"} if bound else {"scripts.sample.x_fee"}
    )
    assert set(modules) == ({run_mutation.MAIN, run_mutation.TRAMPOLINE} if bound else {run_mutation.MAIN})
    run_mutation.HITS.clear()


def test_trampoline_writes_every_mutant_of_the_file_and_names_them_as_mutmut_does(tmp_path: Path) -> None:
    path = "scripts/sample.py"
    (tmp_path / "scripts").mkdir()
    (tmp_path / path).write_text(SAMPLE)
    names = run_mutation.trampoline(tmp_path, path, {1, 2})
    assert names == [f"scripts.sample.{name}" for name in selected_mutant_names(path, SAMPLE, {1, 2})]
    assert len(names) > 1
    assert (tmp_path / path).read_text() == bootstrapped(selected_mutants(path, SAMPLE, {1, 2})[0], LIGHT_BOOTSTRAP)


def test_trampoline_names_the_file_mutmut_refuses_a_pragma_in(tmp_path: Path) -> None:
    path = "scripts/sample.py"
    (tmp_path / "scripts").mkdir()
    (tmp_path / path).write_text(
        "def fee(amount, rate):\n    # pragma: no mutate start\n    return amount * rate + 1\n"
    )
    with pytest.raises(PragmaParseError, match="scripts/sample.py:2"):
        run_mutation.trampoline(tmp_path, path, {1, 2, 3})


@pytest.mark.feature("lab-mutants-read-no-mutmut-config")
def test_trampoline_reads_no_mutmut_config_from_the_working_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = "scripts/sample.py"
    tree, elsewhere = tmp_path / "tree", tmp_path / "elsewhere"
    (tree / "scripts").mkdir(parents=True)
    elsewhere.mkdir()
    (tree / path).write_text(SAMPLE)
    monkeypatch.chdir(REPO)
    expected = [f"scripts.sample.{name}" for name in selected_mutant_names(path, SAMPLE, {1, 2})]
    monkeypatch.chdir(elsewhere)
    monkeypatch.setattr(configuration, "_config", None)
    monkeypatch.setattr(configuration.Config, "get", stats_recorder_only)
    assert run_mutation.trampoline(tree, path, {1, 2}) == expected
    assert len(expected) > 1
    assert vars(configuration)["_config"] is None


@pytest.mark.feature("lab-mutation-units-work-on-the-change")
def test_trampoline_rewrites_only_the_functions_the_changed_lines_meet(tmp_path: Path) -> None:
    path = "scripts/sample.py"
    (tmp_path / "scripts").mkdir()
    (tmp_path / path).write_text(BOTH)
    names = run_mutation.trampoline(tmp_path, path, {6})
    assert names == [f"scripts.sample.{name}" for name in selected_mutant_names(path, BOTH, {5, 6})]
    assert len(names) > 1
    assert {name.rpartition("__mutmut_")[0] for name in names} == {"scripts.sample.x_tax"}
    written = (tmp_path / path).read_text()
    assert written == bootstrapped(selected_mutants(path, BOTH, {5, 6})[0], LIGHT_BOOTSTRAP)
    assert SAMPLE in written
    assert "x_fee" not in written


@pytest.mark.feature("lab-mutation-units-work-on-the-change")
def test_trampoline_leaves_a_file_no_function_of_which_meets_the_changed_lines_as_it_was(tmp_path: Path) -> None:
    path = "scripts/sample.py"
    source = "LIMIT = 1\n\n\n" + SAMPLE
    (tmp_path / "scripts").mkdir()
    (tmp_path / path).write_text(source)
    assert run_mutation.trampoline(tmp_path, path, {1}) == []
    assert (tmp_path / path).read_text() == source
    assert run_mutation.trampoline(tmp_path, path, set()) == []
    assert (tmp_path / path).read_text() == source


@pytest.mark.feature("lab-mutation-units-work-on-the-change")
def test_trampoline_keeps_the_wrappers_of_a_decorated_function_on_its_trampoline_alone(tmp_path: Path) -> None:
    path = "scripts/sample.py"
    source = "import functools\n\n\n" + SAMPLE + "\n\n@functools.cache\ndef tax(amount):\n    return amount - 2\n"
    (tmp_path / "scripts").mkdir()
    (tmp_path / path).write_text(source)
    every = set(range(1, 11))
    names = run_mutation.trampoline(tmp_path, path, every)
    assert names == [f"scripts.sample.{name}" for name in selected_mutant_names(path, source, every)]
    assert {name.rpartition("__mutmut_")[0] for name in names} == {"scripts.sample.x_fee", "scripts.sample.x_tax"}
    assert (tmp_path / path).read_text() == bootstrapped(selected_mutants(path, source, every)[0], LIGHT_BOOTSTRAP)


@pytest.mark.feature("lab-mutated-file-loads-in-a-started-program")
@pytest.mark.parametrize("head", ["", '"""What it holds."""\n\nfrom __future__ import annotations\n\n'])
def test_a_mutated_file_loads_in_a_program_started_from_a_folder_without_settings(tmp_path: Path, head: str) -> None:
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/sample.py").write_text(head + SAMPLE)
    lines = len(head.splitlines())
    assert len(run_mutation.trampoline(tmp_path, "scripts/sample.py", {lines + 1, lines + 2})) > 1
    started = subprocess.run(
        [sys.executable, "-c", "from scripts.sample import fee; print(fee(2, 3))"],
        cwd=tmp_path,
        env={"PATH": os.defpath},
        capture_output=True,
        text=True,
    )
    assert (started.returncode, started.stdout) == (0, "7\n"), started.stderr


@pytest.mark.parametrize("code, status", [(0, "survived"), (1, "killed"), (3, "suspicious"), (-9, "suspicious")])
def test_a_child_exit_code_names_its_mutmut_status(code: int, status: str) -> None:
    assert run_mutation.status_of(code) == status


@pytest.mark.parametrize(
    "count, seconds, budget, cap, expected",
    [
        (10, 1.0, 60.0, 4, 1),
        (10, 12.0, 60.0, 4, 2),
        (10, 13.0, 60.0, 4, 3),
        (10, 100.0, 60.0, 4, 4),
        (0, 1.0, 60.0, 4, 1),
    ],
)
def test_mutants_run_side_by_side_only_when_in_turn_they_overrun_the_budget(
    count: int, seconds: float, budget: float, cap: int, expected: int
) -> None:
    assert run_mutation.lanes(count, seconds, budget, cap) == expected


@pytest.mark.parametrize(
    "failures, code, expected",
    [
        ([0, 1, 0], 1, [("t0", "t1"), ("t1", "t2")]),
        ([0, 0], 0, [("t0", "t1"), ("t1", None)]),
        ([1], 1, [("t0", None)]),
        ([], 0, []),
    ],
)
def test_items_run_in_order_and_stop_at_the_first_failure(
    failures: list[int], code: int, expected: list[tuple[str, str | None]]
) -> None:
    session = SimpleNamespace(testsfailed=0)
    calls: list[tuple[str, str | None]] = []
    assert run_mutation.run_items(as_session(session), fake_items(session, failures, calls)) == code
    assert calls == expected


def test_the_recorder_plugin_starts_each_test_afresh_and_records_its_reports() -> None:
    recorder = Recorder()
    plugin = recorder.plugin()
    assert (plugin.pytest_runtest_logstart, plugin.pytest_runtest_logreport) == (recorder.start, recorder.record)


def test_the_recorder_credits_each_hit_function_to_its_test_and_sums_its_phase_seconds() -> None:
    recorder = Recorder()
    run_mutation.HITS.add("scripts.sample.x_stale")
    recorder.start()
    assert run_mutation.HITS == set()
    run_mutation.HITS.add("scripts.sample.x_fee")
    recorder.record(report("tests/test_a.py::test_one", 0.25))
    recorder.record(report("tests/test_a.py::test_one", 0.5))
    recorder.start()
    run_mutation.HITS.add("scripts.sample.x_rate")
    recorder.record(report("tests/test_a.py::test_two", 1.0))
    run_mutation.HITS.clear()
    assert recorder.tests == {
        "scripts.sample.x_fee": {"tests/test_a.py::test_one"},
        "scripts.sample.x_rate": {"tests/test_a.py::test_two"},
    }
    assert recorder.durations == {"tests/test_a.py::test_one": 0.75, "tests/test_a.py::test_two": 1.0}


@pytest.mark.parametrize("failures, code", [([0, 1], 1), ([0, 0], 0)])
def test_a_child_selects_its_mutant_and_runs_the_remembered_killer_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failures: list[int], code: int
) -> None:
    monkeypatch.setenv(run_mutation.SWITCH, run_mutation.environ.get(run_mutation.SWITCH, ""))
    memory = KillMemory(tmp_path / "killers")
    memory.prepare("scripts.sample.x_fee__mutmut_1", ["t1"])
    memory.pytest_runtest_logreport(report("t1", failed=True))
    session = SimpleNamespace(testsfailed=0)
    calls: list[tuple[str, str | None]] = []
    items = {item.nodeid: item for item in fake_items(session, failures, calls)}
    loop = WarmLoop([], ["t0", "gone", "t1"], memory, 1)
    assert loop.child(as_session(session), items, "scripts.sample.x_fee__mutmut_2") == code
    assert run_mutation.environ[run_mutation.SWITCH] == "scripts.sample.x_fee__mutmut_2"
    assert calls[0] == ("t1", "t0")
    assert calls == ([("t1", "t0")] if code else [("t1", "t0"), ("t0", None)])


def test_a_forked_parent_returns_the_child_pid_without_grading(monkeypatch: pytest.MonkeyPatch) -> None:
    loop = WarmLoop(["m"], ["t"], KillMemory(Path("unused")), 1)
    monkeypatch.setattr(run_mutation, "fork", lambda: 4242)
    monkeypatch.setattr(loop, "child", lambda *args: pytest.fail("the parent graded the mutant"))
    assert loop.fork(as_session(SimpleNamespace()), {}, "m") == 4242


@pytest.mark.parametrize("graded, code", [(1, 1), (0, 0), (None, run_mutation.CRASHED)])
def test_a_forked_child_exits_with_its_grade_and_a_crash_exits_suspicious(
    monkeypatch: pytest.MonkeyPatch, graded: int | None, code: int
) -> None:
    loop = WarmLoop(["m"], ["t"], KillMemory(Path("unused")), 1)
    session = as_session(SimpleNamespace())
    items = cast(Mapping[str, pytest.Item], {"t": SimpleNamespace(nodeid="t")})
    graded_calls: list[tuple[pytest.Session, Mapping[str, pytest.Item], str]] = []

    def child(child_session: pytest.Session, child_items: Mapping[str, pytest.Item], name: str) -> int:
        graded_calls.append((child_session, child_items, name))
        if graded is None:
            raise RuntimeError("the child crashed")
        return graded

    monkeypatch.setattr(run_mutation, "fork", lambda: 0)
    monkeypatch.setattr(run_mutation, "lead", lambda _: None)
    monkeypatch.setattr(run_mutation, "_exit", exit_with)
    monkeypatch.setattr(loop, "child", child)
    with pytest.raises(Exited) as exited:
        loop.fork(session, items, "m")
    assert exited.value.args == (code,)
    assert graded_calls == [(session, items, "m")]


def test_the_loop_forks_each_mutant_at_most_lanes_at_a_time_and_rows_its_status_and_seconds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(run_mutation, "monotonic", clock(1.0, 5.0, 6.0, 6.5, 7.0, 7.5, 8.0, 10.0))
    loop = WarmLoop(["m1", "m2", "m3"], ["t"], KillMemory(Path("unused")), 2)
    alive: list[int] = []
    forked: list[tuple[str, int]] = []
    finished = iter([(999, 0), (101, 256), (102, 0), (103, 256)])

    def fork(forked_session: pytest.Session, items: Mapping[str, pytest.Item], name: str) -> int:
        assert forked_session is session
        pid = 101 + len(forked)
        alive.append(pid)
        forked.append((name, len(alive)))
        assert set(items) == {"t"}
        return pid

    def reaped() -> tuple[int, int]:
        pid, status = next(finished)
        if pid in alive:
            alive.remove(pid)
        return pid, status

    frozen: list[int] = []
    monkeypatch.setattr(loop, "fork", fork)
    monkeypatch.setattr(run_mutation, "wait", reaped)
    monkeypatch.setattr(run_mutation, "freeze", lambda: frozen.append(len(forked)))
    session = SimpleNamespace(testsfailed=0, items=[SimpleNamespace(nodeid="t")])
    assert loop.plugin().pytest_runtestloop(as_session(session)) is True
    assert frozen == [0]
    assert forked == [("m1", 1), ("m2", 2), ("m3", 2)]
    assert loop.collection == 4.0
    assert loop.rows == [Row("m1", "killed", 1.0), Row("m2", "survived", 1.5), Row("m3", "killed", 2.5)]


def test_a_failed_collection_forks_nothing_and_leaves_the_session_to_pytest(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(run_mutation, "monotonic", clock(2.0, 5.0))
    loop = WarmLoop(["m1"], ["t"], KillMemory(Path("unused")), 1)
    monkeypatch.setattr(loop, "fork", lambda *args: pytest.fail("forked after a failed collection"))
    monkeypatch.setattr(run_mutation, "freeze", lambda: pytest.fail("froze after a failed collection"))
    assert loop.collection == 0.0
    assert loop.run(as_session(SimpleNamespace(testsfailed=1, items=[]))) is None
    assert loop.collection == 3.0
    assert loop.rows == []


def test_a_unit_without_covering_tests_grades_no_tests_without_collecting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(run_mutation, "pytest", SimpleNamespace(main=lambda *args, **kwargs: pytest.fail("collected")))
    unit = Unit("mutant", "key", ("m1", "m2"))
    rows, collection = run_mutation.mutants(unit, {}, KillMemory(Path("unused")), OPTIONS, 60.0, 4, Path("tree"))
    assert rows == [Row("m1", "no tests", 0.0), Row("m2", "no tests", 0.0)]
    assert collection == 0.0


@pytest.mark.parametrize("status", [0, 2])
def test_a_unit_collects_its_fastest_tests_first_once_in_one_pytest_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    monkeypatch.setenv(run_mutation.SWITCH, run_mutation.environ.get(run_mutation.SWITCH, ""))
    memory = KillMemory(tmp_path / "killers")
    sessions: list[tuple[list[str], list[Any], str]] = []
    trees: list[Path] = []

    def main(args: list[str], plugins: list[Any]) -> int:
        sessions.append((args, plugins, run_mutation.environ[run_mutation.SWITCH]))
        loop = plugins[0].pytest_runtestloop.__self__
        loop.rows = [Row("m1", "killed", 0.5)]
        loop.collection = 2.0
        return status

    monkeypatch.setattr(run_mutation, "pytest", SimpleNamespace(main=main))
    monkeypatch.setattr(run_mutation, "under_test", sessions_in(trees))
    unit = Unit("mutant", "key", ("m1", "m2", "m3"))
    tests = {"tests/test_a.py::a_slow_one": 30.0, "tests/test_a.py::b_fast_one": 10.0}
    if status:
        with pytest.raises(SystemExit) as stopped:
            run_mutation.mutants(unit, tests, memory, OPTIONS, 60.0, 4, tmp_path)
        assert stopped.value.code == status
        assert trees == [tmp_path]
        return
    graded = run_mutation.mutants(unit, tests, memory, OPTIONS, 60.0, 4, tmp_path)
    assert graded == ([Row("m1", "killed", 0.5)], 2.0)
    assert trees == [tmp_path]
    [(args, plugins, switch)] = sessions
    loop = plugins[0].pytest_runtestloop.__self__
    assert args == [*OPTIONS, "tests/test_a.py::b_fast_one", "tests/test_a.py::a_slow_one"]
    assert plugins[1] is memory
    assert switch == ""
    assert (loop.members, loop.tests, loop.memory, loop.lanes) == (
        ("m1", "m2", "m3"),
        ["tests/test_a.py::b_fast_one", "tests/test_a.py::a_slow_one"],
        memory,
        2,
    )


def test_stats_collection_traces_one_session_and_returns_one_result(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(run_mutation.SWITCH, run_mutation.environ.get(run_mutation.SWITCH, ""))
    monkeypatch.setattr(run_mutation, "process_time", clock(2.0, 5.5))
    switches: list[str] = []

    def main(args: list[str], plugins: list[Any]) -> int:
        assert args == [*OPTIONS, "tests/test_a.py"]
        switches.append(run_mutation.environ[run_mutation.SWITCH])
        [recorder] = plugins
        recorder.pytest_runtest_logstart()
        run_mutation.HITS.update({"scripts.sample.x_fee", "scripts.sample.x_rate"})
        recorder.pytest_runtest_logreport(report("tests/test_a.py::test_b", 0.5))
        recorder.pytest_runtest_logreport(report("tests/test_a.py::test_a", 0.25))
        run_mutation.HITS.clear()
        return 1

    trees: list[Path] = []
    monkeypatch.setattr(run_mutation, "pytest", SimpleNamespace(main=main))
    monkeypatch.setattr(run_mutation, "under_test", sessions_in(trees))
    [result] = run_mutation.collect(Path("tree"), OPTIONS, ["tests/test_a.py"])
    assert switches == ["stats"]
    assert trees == [Path("tree")]
    assert result == {
        "status": 1,
        "tests": {
            "scripts.sample.x_fee": ["tests/test_a.py::test_a", "tests/test_a.py::test_b"],
            "scripts.sample.x_rate": ["tests/test_a.py::test_a", "tests/test_a.py::test_b"],
        },
        "durations": {"tests/test_a.py::test_b": 0.5, "tests/test_a.py::test_a": 0.25},
        "cpu": 3.5,
    }


@pytest.mark.feature("lab-stats-of-a-test-file-with-no-test")
@pytest.mark.parametrize(
    "code, status",
    [
        (pytest.ExitCode.OK, 0),
        (pytest.ExitCode.TESTS_FAILED, 1),
        (pytest.ExitCode.INTERRUPTED, 2),
        (pytest.ExitCode.INTERNAL_ERROR, 3),
        (pytest.ExitCode.USAGE_ERROR, 4),
        (pytest.ExitCode.NO_TESTS_COLLECTED, 0),
    ],
)
def test_only_the_no_tests_collected_code_reads_as_a_passing_stats_status(code: pytest.ExitCode, status: int) -> None:
    assert run_mutation.collected_status(int(code)) == status


@pytest.mark.feature("lab-stats-of-a-test-file-with-no-test")
def test_a_stats_collection_that_collects_no_test_is_an_empty_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(run_mutation.SWITCH, run_mutation.environ.get(run_mutation.SWITCH, ""))
    empty = SimpleNamespace(main=lambda args, plugins: pytest.ExitCode.NO_TESTS_COLLECTED)  # pyright: ignore[reportUnknownLambdaType]
    monkeypatch.setattr(run_mutation, "pytest", empty)

    monkeypatch.setattr(run_mutation, "under_test", sessions_in([]))
    [result] = run_mutation.collect(tmp_path, OPTIONS, [HOLDS_NO_TEST])

    assert (result["status"], result["tests"], result["durations"]) == (0, {}, {})


def test_stats_read_the_content_keyed_cache_and_collect_its_misses_here(monkeypatch: pytest.MonkeyPatch) -> None:
    collected: list[tuple[Any, ...]] = []
    monkeypatch.setattr(run_mutation, "collect", lambda *args: collected.append(args) or [{"status": 0}])

    def cached(
        root: Path,
        cache: Path,
        changes: dict[str, Any],
        files: list[str],
        options: list[str],
        collect: Any,
        batches: Batches,
    ) -> list[dict[str, Any]]:
        assert (root, cache, changes, files, options) == (Path("root"), Path("cache"), {}, ["tests/test_a.py"], OPTIONS)
        graph = cast(Any, batches.graph)
        assert batches == Batches(run_mutation.BATCH, run_mutation.side_by_side, float("inf"), graph)
        assert (graph.func, graph.keywords) == (run_mutation.KeptInputs, {"folder": Path("cache")})
        return [{"reused": True}, *collect(["tests/test_a.py"])]

    monkeypatch.setattr(run_mutation, "collect_cached_stats", cached)
    records = run_mutation.stats(Path("root"), Path("cache"), ("tests/test_a.py",), tuple(OPTIONS), Path("tree"))
    assert records == [{"reused": True}, {"status": 0}]
    assert collected == [(Path("tree"), tuple(OPTIONS), ["tests/test_a.py"])]


def leaving(command: str) -> Callable[[], list[dict[str, Any]]]:
    return lambda: os.execv("/bin/sh", ["sh", "-c", command])


def raising() -> list[dict[str, Any]]:
    raise ValueError("no answer")


@pytest.mark.feature("lab-stopped-trace-keeps-its-batches")
@pytest.mark.parametrize(
    "ending, code", [(leaving("exit 5"), 5), (leaving("exit 0"), 0), (leaving("kill -9 $$"), -9), (raising, 3)]
)
def test_a_trace_child_that_ends_without_an_answer_ends_the_runner_with_its_code(
    ending: Callable[[], Any], code: int
) -> None:
    with pytest.raises(SystemExit) as ended:
        list(run_mutation.side_by_side(lambda _: ending(), [["tests/test_a.py"]]))
    assert ended.value.code == code


@pytest.mark.feature("lab-stopped-trace-keeps-its-batches")
def test_a_trace_child_leaves_this_process_as_it_was() -> None:
    seen: list[int] = []

    def trace(_: list[str]) -> list[dict[str, Any]]:
        seen.append(1)
        return [{"status": 0, "pid": os.getpid(), "seen": len(seen), "frozen": gc.get_freeze_count()}]

    frozen = gc.get_freeze_count()
    [(_, [answer])] = run_mutation.side_by_side(trace, [["tests/test_a.py"]])
    assert answer["frozen"] > frozen == gc.get_freeze_count()
    assert (answer["seen"], seen) == (1, [])
    assert answer["pid"] != os.getpid()


def own_child_ends() -> bool:
    """Whether the ending of a timed out test, run here, ends the child started after it."""
    scope = ci_test_processes.TestProcesses()
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
    try:
        scope.end()
        return child.wait(timeout=20) == -signal.SIGKILL
    except subprocess.TimeoutExpired:
        return False
    finally:
        child.kill()
        child.wait()


def living(pid: int) -> bool:
    """Whether this process still runs; one that ended and waits for its new parent to collect it does not."""
    try:
        return Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[0] != "Z"
    except (FileNotFoundError, ProcessLookupError):
        return False


def test_a_forked_child_whose_runner_is_gone_does_no_work(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(run_mutation, "setsid", lambda: None)
    monkeypatch.setattr(run_mutation, "CDLL", lambda *_, **__: SimpleNamespace(prctl=lambda *_: 0))
    monkeypatch.setattr(run_mutation, "_exit", exit_with)
    worked: list[int] = []
    for parent in (os.getppid() + 1, os.getppid()):
        with pytest.raises(Exited) as exited:
            run_mutation.leave(lambda: worked.append(1) or 0, parent)
        assert exited.value.args == ((0,) if worked else (run_mutation.CRASHED,))
    assert worked == [1]


@pytest.mark.feature("lab-mutation-lanes-lead-their-session")
def test_a_traced_test_can_end_the_child_it_started() -> None:
    [(_, [record])] = run_mutation.side_by_side(lambda _: [{"status": 0, "ended": own_child_ends()}], [["t"]])
    assert record["ended"]


@pytest.mark.feature("lab-mutation-lanes-lead-their-session")
def test_a_test_that_grades_a_mutant_can_end_the_child_it_started(monkeypatch: pytest.MonkeyPatch) -> None:
    loop = WarmLoop(["m"], ["t"], KillMemory(Path("unused")), 1)
    monkeypatch.setattr(loop, "child", lambda *_: 0 if own_child_ends() else 1)
    _, status = os.waitpid(loop.fork(as_session(SimpleNamespace()), {}, "m"), 0)
    assert os.waitstatus_to_exitcode(status) == 0


@pytest.mark.feature("lab-mutation-lanes-lead-their-session")
def test_a_lane_ends_with_the_group_of_its_runner(tmp_path: Path) -> None:
    mark = tmp_path / "lane"
    script = (
        "import os, sys, time\nfrom pathlib import Path\nfrom scripts.ci_lab import run_mutation\n"
        "def trace(_):\n    Path(sys.argv[1]).write_text(f'{os.getpid()} ')\n    time.sleep(60)\n"
        "list(run_mutation.side_by_side(trace, [['t']]))\n"
    )
    runner = subprocess.Popen([sys.executable, "-c", script, str(mark)], cwd=REPO, start_new_session=True)
    until = time.monotonic() + 30
    while not (mark.exists() and mark.read_text().endswith(" ")) and time.monotonic() < until:
        time.sleep(0.01)
    lane = int(mark.read_text())
    os.killpg(runner.pid, signal.SIGKILL)
    runner.wait()
    until = time.monotonic() + 20
    while (left := living(lane)) and time.monotonic() < until:
        time.sleep(0.01)
    assert not left


@pytest.mark.feature("lab-stats-batches-side-by-side")
@pytest.mark.parametrize("red", ["crashed", "failed"])
def test_a_red_batch_lets_the_batches_beside_it_end_and_starts_no_other(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, red: str
) -> None:
    monkeypatch.setattr(run_mutation, "LANES", 2)

    def reaped(name: str) -> bool:
        mark = tmp_path / name
        return mark.exists() and bool(text := mark.read_text()) and not Path(f"/proc/{text}").exists()

    def trace(chosen: list[str]) -> list[dict[str, Any]]:
        [name] = chosen
        (tmp_path / name).write_text(str(os.getpid()))
        (tmp_path / "lanes").write_text(str(os.getppid()))
        until = time.monotonic() + 20
        while name == "beside" and not reaped("red") and time.monotonic() < until:
            time.sleep(0.01)
        if name == "red" and red == "crashed":
            raise ValueError(red)
        return [{"status": int(name == "red"), "name": name}]

    seen: list[tuple[int, str]] = []
    with pytest.raises(SystemExit) if red == "crashed" else contextlib.nullcontext() as ended:
        for index, [record] in run_mutation.side_by_side(trace, [["red"], ["beside"], ["later"]]):
            seen.append((index, record["name"]))

    assert seen == ([(1, "beside")] if red == "crashed" else [(0, "red"), (1, "beside")])
    assert ended is None or ended.value.code == run_mutation.CRASHED
    assert not (tmp_path / "later").exists()
    assert all(reaped(name) for name in ("red", "beside", "lanes"))


@pytest.mark.feature("lab-stats-batches-side-by-side")
def test_no_more_batches_than_lanes_run_at_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(run_mutation, "LANES", 2)
    running = tmp_path / "running"
    running.mkdir()

    def trace(chosen: list[str]) -> list[dict[str, Any]]:
        [name] = chosen
        (tmp_path / name).touch()
        (running / name).touch()
        until = time.monotonic() + 20
        while name in "ab" and not (tmp_path / "ab".replace(name, "")).exists() and time.monotonic() < until:
            time.sleep(0.01)
        beside = len(list(running.iterdir()))
        (running / name).unlink()
        return [{"status": 0, "beside": beside, "waited": time.monotonic() >= until}]

    found = dict(run_mutation.side_by_side(trace, [[name] for name in "abcde"]))
    assert sorted(found) == [0, 1, 2, 3, 4]
    assert all(record["beside"] <= 2 and not record["waited"] for [record] in found.values())


@pytest.mark.feature("lab-stats-batches-side-by-side")
def test_the_lanes_go_on_while_the_records_of_a_batch_are_stored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(run_mutation, "LANES", 1)

    def trace(chosen: list[str]) -> list[dict[str, Any]]:
        (tmp_path / chosen[0]).touch()
        return [{"status": 0}]

    ended = run_mutation.side_by_side(trace, [["first"], ["second"]])
    assert next(ended)[0] == 0
    until = time.monotonic() + 20
    while not (tmp_path / "second").exists() and time.monotonic() < until:
        time.sleep(0.01)
    assert (tmp_path / "second").exists()
    assert [index for index, _ in ended] == [1]


def test_a_stats_request_returns_its_records(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[Any, ...]] = []
    monkeypatch.setattr(run_mutation, "stats", lambda *args: calls.append(args) or [{"status": 0}])
    request = {
        "kind": "stats",
        "key": "k",
        "members": ["tests/test_a.py"],
        "options": OPTIONS,
        "root": "r",
        "cache": "c",
        "tree": "t",
    }
    assert run_mutation.run(request) == {"stats": [{"status": 0}]}
    assert calls == [(Path("r"), Path("c"), ("tests/test_a.py",), OPTIONS, Path("t"))]


def test_a_mutant_request_returns_its_rows_and_collection_seconds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[Any, ...]] = []

    def graded(*args: Any) -> tuple[list[Row], float]:
        calls.append(args)
        return [Row("m1", "killed", 0.5)], 2.0

    monkeypatch.setattr(run_mutation, "mutants", graded)
    monkeypatch.chdir(tmp_path)
    request = {
        "kind": "mutant",
        "key": "k",
        "members": ["m1"],
        "options": OPTIONS,
        "tests": {"t": 1.0},
        "killers": "killers",
        "budget": 60.0,
        "cap": 4,
    }
    result = run_mutation.run(request)
    assert result == {"collection_seconds": 2.0, "rows": [{"name": "m1", "status": "killed", "seconds": 0.5}]}
    [(unit, tests, memory, options, budget, cap, tree)] = calls
    assert (unit, tests, options, budget, cap) == (Unit("mutant", "k", ("m1",)), {"t": 1.0}, OPTIONS, 60.0, 4)
    assert memory.folder == Path("killers")
    assert tree == tmp_path


def test_main_installs_the_light_main_and_writes_the_result(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    installed: list[Any] = []
    monkeypatch.setattr(run_mutation, "install", installed.append)
    monkeypatch.setattr(run_mutation, "run", lambda request: {"echo": request})
    (tmp_path / "request.json").write_text(json.dumps({"kind": "stats"}))
    assert run_mutation.main([str(tmp_path / "request.json"), str(tmp_path / "result.json")]) == 0
    assert installed == [sys.modules]
    assert json.loads((tmp_path / "result.json").read_text()) == {"echo": {"kind": "stats"}}


@pytest.mark.feature("lab-mutation-protected-runner")
@pytest.mark.parametrize("raises", [False, True])
def test_a_session_runs_in_its_tree_with_its_package_then_hands_the_runner_back_its_own(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, raises: bool
) -> None:
    head = tmp_path / "head"
    head.mkdir()
    (tmp_path / "grader").mkdir()
    monkeypatch.chdir(tmp_path / "grader")
    start = os.getcwd()
    own = {name: ModuleType(name) for name in ("scripts", "scripts.ci_lab.run_mutation")}
    others = {"scriptsx": ModuleType("scriptsx"), "pytest": pytest}
    modules: dict[str, ModuleType] = {**own, **others}
    path = [start, "site"]
    seen: list[tuple[str, list[str], list[str]]] = []

    def session() -> int:
        seen.append((os.getcwd(), sorted(modules), list(path)))
        modules.update({name: ModuleType(name) for name in ("scripts", "scripts.alpha")})
        path.insert(0, "inserted")
        if raises:
            raise RuntimeError("session")
        return 7

    if raises:
        with pytest.raises(RuntimeError, match="^session$"):
            run_mutation.under_test(head, session, modules, path)
    else:
        assert run_mutation.under_test(head, session, modules, path) == 7
    assert seen == [(str(head), ["pytest", "scriptsx"], [str(head), "site"])]
    assert modules == {**own, **others}
    assert (os.getcwd(), path) == (start, [start, "site"])


def corpus(path: Path, mode: str) -> Path:
    for package in ("hooks", "scripts", "tests"):
        (path / package).mkdir(parents=True)
    (path / "hooks/__init__.py").touch()
    (path / "scripts/__init__.py").touch()
    place_flake_ledger(path / "tests")
    for folder in ("scripts/ci_mutation", "scripts/ci_lab"):
        shutil.copytree(REPO / folder, path / folder, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    (path / "pyproject.toml").write_text("[tool.pytest.ini_options]\n")
    (path / plant.SAMPLE).write_text(plant.SOURCE)
    (path / plant.TEST).write_text(plant.TESTS[mode])
    return path


def lab(tree: Path, request: dict[str, Any]) -> dict[str, Any]:
    (tree / "request.json").write_text(json.dumps(request))
    subprocess.run(
        [sys.executable, "-m", "scripts.ci_lab.run_mutation", "request.json", "result.json"],
        cwd=tree,
        check=True,
        timeout=50,
    )
    return json.loads((tree / "result.json").read_text())


def graded_by_lab(
    work: Path, tree: Path, names: list[str], tests: dict[str, float], under: Path | None = None
) -> dict[str, Any]:
    request = {
        "kind": "mutant",
        "key": "lab",
        "members": names,
        "options": OPTIONS,
        "tests": tests,
        "killers": str(work / "killers"),
        "budget": 60.0,
        "cap": 2,
        **({"tree": str(under)} if under else {}),
    }
    started = time.monotonic()
    graded = lab(tree, request)
    return {**graded, "elapsed": time.monotonic() - started}


def statuses(rows: list[dict[str, Any]]) -> dict[str, str]:
    return {row["name"]: row["status"] for row in rows}


@pytest.mark.feature("lab-stats-of-a-test-file-with-no-test")
def test_the_runner_answers_a_stats_request_over_a_test_file_that_holds_no_test(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    tree = corpus(tmp_path / "tree", "kill")
    (tree / HOLDS_NO_TEST).write_text("LIMIT = 1\n")
    subprocess.run(["git", "init", "-q"], cwd=tree, check=True)
    subprocess.run(["git", "add", "-A"], cwd=tree, check=True)
    run_mutation.trampoline(tree, plant.SAMPLE, {1, 2})
    alone = subprocess.run([sys.executable, "-m", "pytest", *OPTIONS, HOLDS_NO_TEST], cwd=tree, timeout=50)
    assert alone.returncode == pytest.ExitCode.NO_TESTS_COLLECTED
    request = {"kind": "stats", "key": "lab", "options": OPTIONS, "root": str(tree)}
    cold, warm = str(tmp_path / "cold"), str(tmp_path / "warm")

    empty = lab(tree, {**request, "members": [HOLDS_NO_TEST], "cache": cold})["stats"]
    lab(tree, {**request, "members": [plant.TEST], "cache": warm})
    both = lab(tree, {**request, "members": [plant.TEST, HOLDS_NO_TEST], "cache": warm})["stats"]

    assert [(record["status"], record["tests"], record["durations"]) for record in empty] == [(0, {}, {})]
    assert {record["status"] for record in both} == {0}
    assert {test for record in both for test in record["tests"].get(FUNCTION, [])}


@pytest.mark.feature("lab-trace-across-conftest-folders")
def test_the_runner_traces_test_files_that_sit_under_different_conftest_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    tree = corpus(tmp_path / "tree", "kill")
    files = ["tests/one/test_fee_one.py", "tests/two/test_fee_two.py"]
    for name in files:
        (tree / name).parent.mkdir()
        (tree / name).with_name("conftest.py").touch()
        (tree / name).write_text(plant.TESTS["kill"])
    subprocess.run(["git", "init", "-q"], cwd=tree, check=True)
    subprocess.run(["git", "add", "-A"], cwd=tree, check=True)
    run_mutation.trampoline(tree, plant.SAMPLE, {1, 2})
    request = {"kind": "stats", "key": "lab", "options": OPTIONS, "root": str(tree), "cache": str(tmp_path / "cache")}

    records = lab(tree, {**request, "members": files})["stats"]

    assert {record["status"] for record in records} == {0}
    reached = {test for record in records for test in record["tests"].get(FUNCTION, [])}
    assert reached == {f"{name}::test_fee" for name in files}


@pytest.fixture(scope="module", params=["kill", "survive"])
def corpus_run(request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    mode = str(request.param)
    work = tmp_path_factory.mktemp(f"lab-{mode}")
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
        reference = run_gate(corpus(work / "reference", mode), {plant.SAMPLE: {1, 2}}, work / "evidence", 50)
        assert reference["not_mutated"] == [], reference["not_mutated"]
        root = corpus(work / "root", mode)
        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        subprocess.run(["git", "add", "-A"], cwd=root, check=True)
        tree = corpus(work / "tree", mode)
        names = run_mutation.trampoline(tree, plant.SAMPLE, {1, 2})
        stats_request = {
            "kind": "stats",
            "key": "lab",
            "members": [plant.TEST],
            "options": OPTIONS,
            "root": str(root),
            "cache": str(work / "cache"),
        }
        records = lab(tree, stats_request)["stats"]
        tests = {test: record["durations"][test] for record in records for test in record["tests"].get(FUNCTION, [])}
        protected = {**stats_request, "tree": str(tree), "cache": str(work / "grader-cache")}
        reached = lab(root, protected)["stats"]
        return {
            "mode": mode,
            "reference": statuses(reference["graded"][0]["rows"]),
            "names": names,
            "tests": tests,
            "graded": graded_by_lab(work, tree, names, tests),
            "untrampolined": graded_by_lab(work, root, names, tests),
            "grader_tests": sorted({test for record in reached for test in record["tests"].get(FUNCTION, [])}),
            "from_grader": graded_by_lab(work, root, names, tests, tree),
        }


def assert_equivalent(corpus_run: dict[str, Any], graded: dict[str, Any]) -> None:
    """Hold graded to the status the selection gate's run_selected gave every corpus mutant."""
    reference = corpus_run["reference"]
    assert corpus_run["tests"], "stats reached no test of the planted function"
    assert sorted(reference) == sorted(corpus_run["names"])
    assert statuses(graded["rows"]) == reference


@pytest.mark.feature("lab-warm-mutant-runner")
def test_the_warm_runner_grades_every_corpus_mutant_as_the_selection_gate_does(corpus_run: dict[str, Any]) -> None:
    assert_equivalent(corpus_run, corpus_run["graded"])


@pytest.mark.parametrize("corpus_run", ["kill"], indirect=True)
@pytest.mark.feature("lab-warm-mutant-runner")
def test_a_runner_that_grades_a_killable_mutant_survived_fails_the_equivalence(corpus_run: dict[str, Any]) -> None:
    planted = corpus_run["untrampolined"]
    assert set(corpus_run["reference"].values()) == {"killed"}
    assert set(statuses(planted["rows"]).values()) == {"survived"}
    with pytest.raises(AssertionError):
        assert_equivalent(corpus_run, planted)


@pytest.mark.feature("lab-mutation-protected-runner")
def test_a_runner_started_from_another_tree_grades_the_tree_it_names_as_the_selection_gate_does(
    corpus_run: dict[str, Any],
) -> None:
    assert corpus_run["grader_tests"] == sorted(corpus_run["tests"])
    assert_equivalent(corpus_run, corpus_run["from_grader"])


@pytest.mark.wall_clock
@pytest.mark.parametrize("corpus_run", ["survive"], indirect=True)
@pytest.mark.feature("lab-warm-mutant-runner")
def test_the_fixed_cost_per_mutant_is_a_fraction_of_the_one_collection(corpus_run: dict[str, Any]) -> None:
    graded = corpus_run["graded"]
    seconds = [row["seconds"] for row in graded["rows"]]
    once = graded["elapsed"] - sum(seconds)
    ratio = statistics.median(seconds) / once
    warnings.warn(
        f"lab warm runner fixed cost ratio {ratio:.4f}: mutant seconds {seconds}, one time seconds {once:.4f}, "
        f"of which collection {graded['collection_seconds']:.4f}"
    )
    assert ratio <= FIXED_COST_RATIO
