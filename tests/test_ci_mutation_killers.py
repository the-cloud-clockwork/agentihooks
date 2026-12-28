import hashlib
import json
import sys
from collections.abc import Iterable
from pathlib import Path
from types import SimpleNamespace

from scripts.ci_mutation import killers, selection

TESTS = ["tests/test_a.py::fast", "tests/test_b.py::middle", "tests/test_c.py::slow"]


def _digest(function):
    return hashlib.sha256(function.encode()).hexdigest()


def _report(nodeid, failed=True):
    return SimpleNamespace(nodeid=nodeid, failed=failed)


def test_a_function_without_a_recorded_kill_keeps_the_duration_order(tmp_path):
    memory = killers.KillMemory(tmp_path / "killers")
    assert memory.order("scripts.a.x_f__mutmut_1", TESTS) == TESTS


def test_tests_covering_the_changed_lines_run_before_faster_fallback_tests(tmp_path):
    memory = killers.KillMemory(tmp_path / "killers", {"scripts.a.": ["tests/test_c.py::slow"]})
    assert memory.order("scripts.b.x_f__mutmut_1", TESTS) == TESTS
    tests = [*TESTS, "tests/test_c.py::slow_too"]
    assert memory.order("scripts.a.x_f__mutmut_1", tests) == [
        "tests/test_c.py::slow",
        "tests/test_a.py::fast",
        "tests/test_b.py::middle",
        "tests/test_c.py::slow_too",
    ]
    parametrized = ["tests/test_a.py::fast", "tests/test_c.py::slow[2]", "tests/test_c.py::slow[1]"]
    assert memory.order("scripts.a.x_f__mutmut_1", parametrized) == [
        "tests/test_c.py::slow[2]",
        "tests/test_c.py::slow[1]",
        "tests/test_a.py::fast",
    ]
    memory.mutant = "scripts.a.x_f__mutmut_1"
    memory.pytest_runtest_logreport(_report("tests/test_b.py::middle"))
    assert memory.order("scripts.a.x_f__mutmut_2", TESTS) == [
        "tests/test_b.py::middle",
        "tests/test_c.py::slow",
        "tests/test_a.py::fast",
    ]


def test_a_test_new_on_the_branch_runs_before_covering_tests_and_after_the_recorded_killer(tmp_path):
    memory = killers.KillMemory(
        tmp_path / "killers", {"scripts.a.": ["tests/test_a.py::fast"]}, ["tests/test_c.py::slow"]
    )
    assert memory.order("scripts.a.x_f__mutmut_1", TESTS) == [
        "tests/test_c.py::slow",
        "tests/test_a.py::fast",
        "tests/test_b.py::middle",
    ]
    assert memory.order("scripts.b.x_f__mutmut_1", TESTS) == [
        "tests/test_c.py::slow",
        "tests/test_a.py::fast",
        "tests/test_b.py::middle",
    ]
    parametrized = ["tests/test_a.py::fast", "tests/test_c.py::slow[2]", "tests/test_c.py::slow[1]"]
    assert memory.order("scripts.a.x_f__mutmut_1", parametrized) == [
        "tests/test_c.py::slow[2]",
        "tests/test_c.py::slow[1]",
        "tests/test_a.py::fast",
    ]
    memory.mutant = "scripts.a.x_f__mutmut_1"
    memory.pytest_runtest_logreport(_report("tests/test_b.py::middle"))  # pyright: ignore[reportArgumentType]
    assert memory.order("scripts.a.x_f__mutmut_2", TESTS) == [
        "tests/test_b.py::middle",
        "tests/test_c.py::slow",
        "tests/test_a.py::fast",
    ]


def test_the_order_is_unchanged_when_no_test_is_new_on_the_branch(tmp_path):
    direct: dict[str, Iterable[str]] = {"scripts.a.": ["tests/test_c.py::slow"]}
    plain = killers.KillMemory(tmp_path / "plain", direct)
    empty = killers.KillMemory(tmp_path / "empty", direct, [])
    unrelated = killers.KillMemory(tmp_path / "unrelated", direct, ["tests/test_z.py::elsewhere"])
    for mutant in ("scripts.a.x_f__mutmut_1", "scripts.b.x_f__mutmut_1"):
        expected = plain.order(mutant, TESTS)
        assert empty.order(mutant, TESTS) == expected
        assert unrelated.order(mutant, TESTS) == expected
    assert plain.order("scripts.a.x_f__mutmut_1", TESTS) == [
        "tests/test_c.py::slow",
        "tests/test_a.py::fast",
        "tests/test_b.py::middle",
    ]


def test_a_test_file_named_as_direct_runs_every_one_of_its_tests_first(tmp_path):
    memory = killers.KillMemory(tmp_path, {"scripts.a.": ["tests/test_a.py"]})
    tests = ["tests/test_tick.py::test_fast", "tests/test_a.py::test_b[1]", "tests/test_ab.py::test_c"]
    assert memory.order("scripts.a.x_f__mutmut_1", tests) == [tests[1], tests[0], tests[2]]
    assert killers.is_direct("tests/test_a.py::test_b[1]", ["tests/test_a.py::test_b"])
    assert not killers.is_direct("tests/test_a.py::test_bc", ["tests/test_a.py::test_b"])
    assert not killers.is_direct("tests/test_ab.py::test_c", ["tests/test_a.py"])
    assert killers.is_direct("tests/test_a.py::TestA::test_b", ["tests/test_a.py"])


def test_the_test_that_killed_a_mutant_runs_first_for_every_later_mutant_of_its_function(tmp_path):
    memory = killers.KillMemory(tmp_path / "killers")
    memory.mutant = "scripts.a.x_f__mutmut_1"
    memory.pytest_runtest_logreport(_report("tests/test_b.py::middle", failed=False))
    memory.pytest_runtest_logreport(_report("tests/test_c.py::slow"))
    memory.pytest_runtest_logreport(_report("tests/test_a.py::fast"))
    assert memory.mutant is None
    later = killers.KillMemory(tmp_path / "killers")
    assert later.order("scripts.a.x_f__mutmut_7", TESTS) == [
        "tests/test_c.py::slow",
        "tests/test_a.py::fast",
        "tests/test_b.py::middle",
    ]
    assert later.order("scripts.a.x_g__mutmut_1", TESTS) == TESTS
    assert later.order("scripts.a.x_f__mutmut_2", TESTS[:2]) == TESTS[:2]
    assert sorted(path.name for path in (tmp_path / "killers").iterdir()) == [_digest("scripts.a.x_f")]


def test_a_report_outside_a_mutant_run_records_nothing(tmp_path):
    memory = killers.KillMemory(tmp_path / "killers")
    memory.pytest_runtest_logreport(_report("tests/test_c.py::slow"))
    assert not (tmp_path / "killers").exists()


def test_the_memory_folder_is_created_with_its_parents_and_reused(tmp_path):
    folder = tmp_path / "evidence" / "work" / "killers"
    for number in (1, 2):
        memory = killers.KillMemory(folder)
        memory.mutant = f"scripts.a.x_f__mutmut_{number}"
        memory.pytest_runtest_logreport(_report(f"tests/test_a.py::t{number}"))
    assert (folder / _digest("scripts.a.x_f")).read_text() == "tests/test_a.py::t2"


def test_a_function_is_named_by_the_text_before_the_first_mutant_marker(tmp_path):
    memory = killers.KillMemory(tmp_path / "killers")
    memory.mutant = "scripts.a.x_f__mutmut_1__mutmut_2"
    memory.pytest_runtest_logreport(_report("tests/test_c.py::slow"))
    assert memory.order("scripts.a.x_f__mutmut_9", TESTS)[0] == "tests/test_c.py::slow"


def test_wrapped_pytest_gets_the_same_runner_and_keeps_its_own_plugins_during_a_mutant_run(tmp_path):
    calls = []

    def execute(runner, params, **kwargs):
        calls.append((runner, params, kwargs))
        return 3

    memory = killers.KillMemory(tmp_path / "killers")
    wrapped = memory.wrap(execute)
    runner, other = object(), object()
    assert wrapped(runner, ["p"], plugins=[other]) == 3
    memory.prepare("scripts.a.x_f__mutmut_1", TESTS)
    assert wrapped(runner, ["q"], plugins=[other]) == 3
    assert wrapped(runner, ["r"]) == 3
    assert calls == [
        (runner, ["p"], {"plugins": [other]}),
        (runner, ["q"], {"plugins": [other, memory]}),
        (runner, ["r"], {"plugins": [memory]}),
    ]


def test_collected_items_run_in_the_requested_order_after_the_conftest_sorts_paths(tmp_path):
    memory = killers.KillMemory(tmp_path / "killers")
    memory.mutant = "scripts.a.x_f__mutmut_1"
    memory.pytest_runtest_logreport(_report("tests/test_c.py::slow"))
    memory.prepare("scripts.a.x_f__mutmut_2", TESTS)
    items = [SimpleNamespace(nodeid=nodeid) for nodeid in ["tests/test_x.py::other", *TESTS]]
    memory.pytest_collection_modifyitems(items)
    assert [item.nodeid for item in items] == [
        "tests/test_c.py::slow",
        "tests/test_a.py::fast",
        "tests/test_b.py::middle",
        "tests/test_x.py::other",
    ]


def test_a_memory_that_prepared_no_mutant_keeps_the_collected_order(tmp_path):
    memory = killers.KillMemory(tmp_path / "killers")
    items = [SimpleNamespace(nodeid=nodeid) for nodeid in TESTS]
    memory.pytest_collection_modifyitems(items)
    assert [item.nodeid for item in items] == TESTS


def test_the_selection_runner_orders_by_kills_and_records_them_only_for_mutants(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    selection_file = tmp_path / "selection.json"
    selection_file.write_text(
        json.dumps(
            {"scripts/a.py": {"lines": [2], "tests": ["tests/test_a.py"], "direct": ["tests/test_b.py::middle"]}}
        )
    )
    runs = []

    class PytestRunner:
        def execute_pytest(self, params, **kwargs):
            plugins = [plugin for plugin in kwargs.get("plugins", []) if hasattr(plugin, "pytest_runtest_logreport")]
            runs.append((list(params), len(plugins)))
            for plugin in plugins:
                plugin.pytest_runtest_logreport(_report("tests/test_c.py::slow"))
            return 1

        def run_tests(self, *, mutant_name, tests):
            return self.execute_pytest(list(tests), plugins=[])

    def cli(args):
        test_runner = runner.PytestRunner()
        test_runner.run_tests(mutant_name="scripts.a.x_f__mutmut_1", tests=TESTS)
        test_runner.run_tests(mutant_name="scripts.a.x_f__mutmut_2", tests=TESTS)
        test_runner.run_tests(mutant_name=None, tests=["tests/test_x.py::t"])

    runner = SimpleNamespace(
        status_by_exit_code={},
        Config=SimpleNamespace(get=lambda: SimpleNamespace(pytest_add_cli_args_test_selection=[])),
        collect_source_file_mutation_data=None,
        PytestRunner=PytestRunner,
        mutmut=SimpleNamespace(),
        cli=cli,
    )
    monkeypatch.setitem(sys.modules, "mutmut", SimpleNamespace(__main__=runner))
    monkeypatch.setenv("CI", "true")
    for name in [name for name in sys.modules if name == "scripts" or name.startswith("scripts.")]:
        monkeypatch.setitem(sys.modules, name, sys.modules[name])
    selection.run_selected(selection_file, (0, 1))
    assert runs == [
        (["tests/test_b.py::middle", "tests/test_a.py::fast", "tests/test_c.py::slow"], 1),
        (["tests/test_c.py::slow", "tests/test_b.py::middle", "tests/test_a.py::fast"], 1),
        (["tests/test_x.py::t"], 0),
    ]
    assert (tmp_path / "killers" / _digest("scripts.a.x_f")).read_text() == "tests/test_c.py::slow"
    assert {path.suffix for path in (tmp_path / "killers").iterdir()} <= {"", ".split", ".cost"}
    assert Path.cwd() == tmp_path


def test_a_mutant_killed_only_by_a_branch_new_test_dies_on_the_first_test_run(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    selection_file = tmp_path / "selection.json"
    new = "tests/test_new.py::test_kills"
    tests = [*TESTS, new]
    selection_file.write_text(
        json.dumps(
            {
                "scripts/a.py": {
                    "lines": [2],
                    "tests": ["tests/test_a.py", "tests/test_new.py"],
                    "direct": ["tests/test_b.py::middle"],
                    "first": [new],
                }
            }
        )
    )
    runs = []

    class PytestRunner:
        def execute_pytest(self, params, **kwargs):
            plugins = [plugin for plugin in kwargs.get("plugins", []) if hasattr(plugin, "pytest_runtest_logreport")]
            runs.append(list(params))
            for plugin in plugins:
                for test in params:
                    plugin.pytest_runtest_logreport(_report(test, failed=test == new))
            return 1

        def run_tests(self, *, mutant_name, tests):
            return self.execute_pytest(list(tests), plugins=[])

    def cli(args):
        PytestRunner().run_tests(mutant_name="scripts.a.x_f__mutmut_1", tests=tests)

    runner = SimpleNamespace(
        status_by_exit_code={},
        Config=SimpleNamespace(get=lambda: SimpleNamespace(pytest_add_cli_args_test_selection=[])),
        collect_source_file_mutation_data=None,
        PytestRunner=PytestRunner,
        mutmut=SimpleNamespace(),
        cli=cli,
    )
    monkeypatch.setitem(sys.modules, "mutmut", SimpleNamespace(__main__=runner))
    monkeypatch.setenv("CI", "true")
    for name in [name for name in sys.modules if name == "scripts" or name.startswith("scripts.")]:
        monkeypatch.setitem(sys.modules, name, sys.modules[name])
    selection.run_selected(selection_file, (0, 1))
    assert runs == [[new, "tests/test_b.py::middle", "tests/test_a.py::fast", "tests/test_c.py::slow"]]
    assert (tmp_path / "killers" / _digest("scripts.a.x_f")).read_text() == new


def test_completed_mutant_cost_survives_a_kill_and_cache_reload(tmp_path, monkeypatch):
    memory = killers.KillMemory(tmp_path / "killers")
    mutant = "scripts.a.x_f__mutmut_1"
    memory.prepare(mutant, TESTS)
    ticks = iter([10.0, 13.5])
    monkeypatch.setattr(killers.time, "monotonic", lambda: next(ticks))

    def execute(runner, params, **kwargs):
        memory.pytest_runtest_logreport(_report(TESTS[0]))
        return 1

    assert memory.wrap(execute)(object(), TESTS) == 1
    restored = killers.KillMemory(memory.folder)
    assert len(list(memory.folder.glob("*.cost"))) == 1
    assert restored.cost(mutant, reversed(TESTS)) == 3.5
    assert restored.killer(mutant) == TESTS[0]
    assert restored.cost(mutant, TESTS[:1]) is None
    assert restored.cost("scripts.a.x_f__mutmut_2", TESTS) is None
    assert {path.suffix for path in memory.folder.iterdir()} <= {"", ".split", ".cost"}


def test_only_completed_mutant_tests_record_cost(tmp_path, monkeypatch):
    import pytest

    memory = killers.KillMemory(tmp_path / "missing" / "killers")
    ticks = iter(range(20))
    monkeypatch.setattr(killers.time, "monotonic", lambda: next(ticks))
    for status in [0, 1, 2, 3, 4, 5]:
        mutant = f"scripts.a.x_f__mutmut_{status}"
        memory.prepare(mutant, TESTS)
        assert memory.wrap(lambda *args, **kwargs: status)(object(), TESTS) == status
        assert memory.cost(mutant, TESTS) == (1.0 if status in [0, 1] else None)
    memory.prepare(None, TESTS)
    assert memory.wrap(lambda *args, **kwargs: 1)(object(), TESTS) == 1

    def failed(*args, **kwargs):
        raise RuntimeError("runner failed")

    mutant = "scripts.a.x_f__mutmut_99"
    memory.prepare(mutant, TESTS)
    with pytest.raises(RuntimeError, match="runner failed"):
        memory.wrap(failed)(object(), TESTS)
    assert memory.cost(mutant, TESTS) is None


def test_kept_splits_survive_a_cache_reload_and_answer_only_for_the_same_tests(tmp_path):
    memory = killers.KillMemory(tmp_path / "missing" / "killers")
    split = {"head": ["fast"], "slices": [["b", "a"], ["c"]], "costs": [9.0, 9.0]}
    memory.keep_splits({"scripts.a.x_f": split})
    restored = killers.KillMemory(memory.folder)
    assert len(list(memory.folder.glob("*.split"))) == 1
    assert restored.split("scripts.a.x_f", ["c", "a", "fast", "b"]) == {"head": ["fast"], "slices": [["a", "b"], ["c"]]}
    assert restored.split("scripts.a.x_f", ["a", "b", "c"]) is None
    assert restored.split("scripts.a.x_f", ["a", "b", "c", "fast", "d"]) is None
    assert restored.split("scripts.a.x_g", ["a", "b", "c", "fast"]) is None
    assert restored.killer("scripts.a.x_f__mutmut_1") is None
    assert {path.suffix for path in memory.folder.iterdir()} <= {"", ".split", ".cost"}


def test_a_torn_cached_record_reads_as_missing(tmp_path, monkeypatch):
    memory = killers.KillMemory(tmp_path / "killers")
    mutant = "scripts.a.x_f__mutmut_1"
    ticks = iter([10.0, 12.0])
    monkeypatch.setattr(killers.time, "monotonic", lambda: next(ticks))
    memory.prepare(mutant, TESTS)
    assert memory.wrap(lambda *args, **kwargs: 0)(object(), TESTS) == 0
    memory.keep_splits({"scripts.a.x_f": {"head": TESTS[:1], "slices": [TESTS[1:]], "costs": [1.0]}})
    assert memory.cost(mutant, TESTS) == 2.0
    assert memory.split("scripts.a.x_f", TESTS) is not None
    for path in [*memory.folder.glob("*.cost"), *memory.folder.glob("*.split")]:
        path.write_text(path.read_text() + "1}")
    assert memory.cost(mutant, TESTS) is None
    assert memory.split("scripts.a.x_f", TESTS) is None
    for path in [*memory.folder.glob("*.cost"), *memory.folder.glob("*.split")]:
        path.write_bytes(b'{"seconds": "\xe2\x82')
    assert memory.cost(mutant, TESTS) is None
    assert memory.split("scripts.a.x_f", TESTS) is None
