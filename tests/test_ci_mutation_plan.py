import json
import re
import subprocess
import threading
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts.ci_mutation import plan


def test_each_mutant_costs_the_measured_worker_seconds_whatever_its_tests_take(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("mutmut.configuration._config", None)
    _project(tmp_path, {"tests/test_sample.py::t": 0.01})
    fast = plan.estimate(tmp_path, {"scripts/sample.py": {2}})
    (tmp_path / ".test_durations").write_text(json.dumps({"tests/test_sample.py::t": 90.0}))
    assert plan.estimate(tmp_path, {"scripts/sample.py": {2}}) == fast
    assert fast[0] == pytest.approx(fast[1] * plan.MUTANT_SECONDS)
    assert plan.MUTANT_SECONDS == 5.6
    assert plan.shard_count(412 * plan.MUTANT_SECONDS, 412, 240, 10) == 3


def test_shared_statistics_replace_flat_costs_before_assigning_shards():
    from scripts.ci_mutation.measured import measured_costs, plan_shards

    names = [f"scripts.sample.x_expensive__mutmut_{i}" for i in range(8)]
    names += [f"scripts.sample.x_cheap__mutmut_{i}" for i in range(8)]
    stats = [
        {
            "tests": {"scripts.sample.x_expensive": ["slow"], "scripts.sample.x_cheap": ["fast"]},
            "durations": {"slow": 200.0, "fast": 1.0},
        }
    ]
    costs = measured_costs(names, stats)
    assert costs[names[0]] >= 200.0
    assert costs[names[-1]] >= 1.0
    assert costs[names[0]] > costs[names[-1]]
    plan = plan_shards(costs, target=100, limit=10)
    assert plan["shards"] > 1
    assert set(plan["assignments"]) == set(names)
    assert plan["units"] == "worker seconds"
    assert plan == plan_shards(dict(reversed(list(costs.items()))), target=100, limit=10)
    expensive_shards = [plan["assignments"][name] for name in names[:8]]
    assert len(set(expensive_shards)) == min(plan["shards"], 8)


@pytest.mark.parametrize("changed", [{2}, {6}, {10, 13, 16}, set(range(1, 22)), set()])
def test_refinement_selects_names_without_rendering_mutant_source(tmp_path, monkeypatch, changed):
    from scripts.ci_mutation import measured
    from scripts.ci_mutation.selection import selected_mutants
    from scripts.ci_mutation.stats import SharedStats, stats_key, write_part

    source = (
        "VALUE = 0\n"
        "def outer(value):\n"
        "    return value + 1\n"
        "\n"
        "class Example:\n"
        "    def __init__(self, value):\n"
        "        self.value = value + 2\n"
        "\n"
        "    @classmethod\n"
        "    def make(cls, value):\n"
        "        return cls(value + 3)\n"
        "\n"
        "    async def result(self):\n"
        "        return self.value + 4\n"
        "\n"
        "    class Nested:\n"
        "        def ignored(self): return 5\n"
        "\n"
        "async def later(value):\n"
        "    return value + 6\n"
        "\n"
        "if True:\n"
        "    def conditional():\n"
        "        return 7\n"
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("mutmut.configuration._config", None)
    _project(tmp_path, {})
    (tmp_path / "sample.py").write_text(source)
    selected = {"sample.py": (changed, ["tests/test_sample.py"])}
    stats = SharedStats(tmp_path / "stats", "head")
    key = stats_key(stats.head, selected)
    write_part(stats.group(0).folder / "part-0.json", key, (0, 1), [])
    _, expected = selected_mutants("sample.py", source, changed)

    def refuse_render(*args, **kwargs):
        pytest.fail("Refinement must not render mutated source")

    monkeypatch.setattr("mutmut.mutation.file_mutation.combine_mutations_to_source", refuse_render)
    plan = measured.refine_plan(tmp_path, selected, stats)
    assert sorted(plan["assignments"]) == sorted(f"sample.{name}" for name in expected)
    assert plan["keys"] == [key]


def test_measured_costs_merge_mappings_keep_slowest_durations_and_cover_missing_nodes():
    from scripts.ci_mutation.measured import measured_costs

    names = [
        "scripts.sample.x_f__mutmut_1",
        "scripts.sample.x_new__mutmut_1",
        "scripts.sample.x_name__mutmut_tag__mutmut_1",
    ]
    results = [
        {
            "tests": {"scripts.sample.x_f": ["fast", "missing"], "scripts.sample.x_name__mutmut_tag": ["fast"]},
            "durations": {"fast": 0.25, "slow": 10},
        },
        {"tests": {"scripts.sample.x_f": ["fast", "missing"]}, "durations": {"fast": 0.1, "slow": 3}},
    ]
    assert measured_costs(names, results) == pytest.approx({names[0]: 18.4125, names[1]: 5.6, names[2]: 5.9125})
    assert measured_costs([names[1]], []) == {names[1]: 5.6}


def test_observed_mutant_execution_costs_drive_balanced_existing_workers(tmp_path, monkeypatch):
    from scripts.ci_mutation import killers
    from scripts.ci_mutation.measured import measured_costs, plan_shards

    monkeypatch.setenv("MUTATION_SHARD_CPU_QUOTA", "3")
    memory = killers.KillMemory(tmp_path)
    names = [f"scripts.sample.x_f__mutmut_{index}" for index in range(8)]
    observations = [20.0, 20.0, 20.0, 20.0, 1.0, 1.0, 1.0, 1.0]
    ticks = iter(value for seconds in observations for value in [100.0, 100.0 + seconds])
    monkeypatch.setattr(killers.time, "monotonic", lambda: next(ticks))
    for name in names:
        memory.prepare(name, ["test"])
        assert memory.wrap(lambda *args, **kwargs: 0)(object(), ["test"]) == 0
    results = [{"tests": {"scripts.sample.x_f": ["test"]}, "durations": {"test": 100.0}}]
    costs = measured_costs(names, results, memory)
    assert costs == dict(zip(names, observations, strict=True))
    plan = plan_shards(costs, target=1, limit=4)
    assert plan["shards"] == 4
    assert plan["shard_worker_seconds"] == [21.0] * 4
    assert set(plan["assignments"]) == set(names)
    assert plan == plan_shards(dict(reversed(list(costs.items()))), target=1, limit=4)
    assert measured_costs(names[:1], results) == {names[0]: 130.6}
    assert measured_costs(names[:1], [], memory) == {names[0]: 5.6}
    changed = [{"tests": {"scripts.sample.x_f": ["different"]}, "durations": {"different": 2.0}}]
    assert measured_costs(names[:1], changed, memory) == {names[0]: 8.1}


def test_split_mutant_measurements_balance_slices_and_match_reported_costs(tmp_path, monkeypatch):
    from scripts.ci_mutation import killers, measured
    from scripts.ci_mutation.mutant_shards import unit_cost, unit_count

    function = "scripts.sample.x_f"
    names = [f"{function}__mutmut_{index}" for index in range(3)]
    split = {"head": ["fast"], "slices": [["left"], ["right"]], "costs": [100.0, 100.0], "head_seconds": 1.0}
    memory = killers.KillMemory(tmp_path)
    ticks = iter([0.0, 9.0, 20.0, 21.0, 30.0, 39.0, 40.0, 41.0])
    monkeypatch.setattr(killers.time, "monotonic", lambda: next(ticks))
    monkeypatch.setattr(measured, "measured_splits", lambda *args: {function: split})
    for name in names[:2]:
        for tests in [["fast", "left"], ["fast", "right"]]:
            memory.prepare(name, tests)
            assert memory.wrap(lambda *args, **kwargs: 0)(object(), tests) == 0
        assert memory.cost(name, ["left", "fast"]) == 9.0
        assert memory.cost(name, ["fast", "right"]) == 1.0
    results = [
        {"tests": {function: ["fast", "left", "right"]}, "durations": {"fast": 1.0, "left": 100.0, "right": 100.0}}
    ]
    plan = measured.measured_plan([(names, results)], memory, limit=2)
    assert plan["shards"] == 2
    assert unit_count(plan) == 6
    assert plan["unit_costs"] == {names[0]: [9.0, 1.0], names[1]: [9.0, 1.0], names[2]: [100.0, 100.0]}
    assert plan["shard_worker_seconds"] == [110.0, 110.0]
    for name, assignment in plan["assignments"].items():
        assert sorted(assignment) == [0, 1]
        for position, index in enumerate(assignment):
            assert unit_cost(plan, name, index) == plan["unit_costs"][name][position]
    assert measured.measured_plan([(list(reversed(names)), results)], memory, limit=2) == plan
    mixed = measured.measured_plan([(["scripts.sample.x_plain__mutmut_1", *names], results)], memory, limit=2)
    assert mixed["unit_costs"] == plan["unit_costs"]
    assert "scripts.sample.x_plain__mutmut_1" in mixed["assignments"]


def test_a_slice_a_probed_shard_ran_alone_is_reused_with_its_head_estimate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.ci_mutation import killers, measured

    function = "scripts.sample.x_f"
    names = [f"{function}__mutmut_{index}" for index in range(2)]
    split = {"head": ["fast"], "slices": [["left"], ["right"]], "costs": [100.0, 100.0], "head_seconds": 2.0}
    memory = killers.KillMemory(tmp_path)
    for tests, seconds in ((["left"], 4.0), (["fast", "right"], 7.0), (["right"], 50.0)):
        path = memory._cost_path(names[0], tests)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"tests": sorted(tests), "seconds": seconds}))
    assert measured.observed_unit(memory, names[0], split, ["left"]) == 6.5
    assert measured.observed_unit(memory, names[0], split, ["right"]) == 7.0
    assert measured.observed_unit(memory, names[1], split, ["left"]) is None
    assert measured.observed_unit(None, names[0], split, ["left"]) is None
    headless = {key: value for key, value in split.items() if key != "head_seconds"}
    assert measured.observed_unit(memory, names[0], headless, ["left"]) == 4.0
    monkeypatch.setattr(measured, "measured_splits", lambda *args: {function: split})
    results = [
        {"tests": {function: ["fast", "left", "right"]}, "durations": {"fast": 1.0, "left": 100.0, "right": 100.0}}
    ]
    plan = measured.measured_plan([(names, results)], memory, limit=2)
    assert plan["unit_costs"] == {names[0]: [6.5, 7.0], names[1]: [100.0, 100.0]}


def test_a_kept_split_is_reused_so_its_unit_costs_stay_observed_when_durations_drift(tmp_path, monkeypatch):
    from scripts.ci_mutation import killers, measured

    function = "scripts.sample.x_f"
    names = [f"{function}__mutmut_{index}" for index in range(3)]
    nodes = ["fast", *(f"t{index}" for index in range(6))]
    memory = killers.KillMemory(tmp_path)

    def results(durations):
        return [{"tests": {function: nodes}, "durations": {"fast": 1.0, **durations}}]

    even = results({f"t{index}": 100.0 for index in range(6)})
    drifted_durations = results({"t0": 250.0, **{f"t{index}": 50.0 for index in range(1, 6)}})
    first = measured.measured_plan([(names, even)], memory, limit=3)
    memory.keep_splits(first["splits"])
    ticks = iter(float(value) for value in range(100))
    monkeypatch.setattr(killers.time, "monotonic", lambda: next(ticks))
    for name in names:
        for chosen in first["splits"][function]["slices"]:
            tests = [*first["splits"][function]["head"], *chosen]
            memory.prepare(name, tests)
            assert memory.wrap(lambda *args, **kwargs: 0)(object(), tests) == 0
    drifted = measured.measured_plan([(names, drifted_durations)], memory, limit=3)
    assert drifted["splits"][function]["head"] == first["splits"][function]["head"]
    assert drifted["splits"][function]["slices"] == first["splits"][function]["slices"]
    assert drifted["unit_costs"] == {name: [1.0] * 3 for name in names}
    slices = first["splits"][function]["slices"]
    seconds = drifted_durations[0]["durations"]
    expected = [plan.MUTANT_SECONDS + 1.25 * (1.0 + sum(seconds[node] for node in chosen)) for chosen in slices]
    assert drifted["splits"][function]["costs"] == pytest.approx(expected)
    assert drifted["splits"][function]["head_seconds"] == 1.0
    fresh = measured.measured_plan([(names, drifted_durations)], killers.KillMemory(tmp_path / "empty"), limit=3)
    assert fresh["splits"][function]["slices"] != first["splits"][function]["slices"]
    changed = [{"tests": {function: [*nodes, "t6"]}, "durations": {**drifted_durations[0]["durations"], "t6": 50.0}}]
    assert 1.0 not in measured.measured_plan([(names, changed)], memory, limit=3)["unit_costs"][names[0]]


def test_a_kept_split_wider_than_the_shard_limit_is_cut_again(tmp_path):
    from scripts.ci_mutation import killers, measured

    function = "scripts.sample.x_f"
    nodes = ["fast", "a", "b", "c"]
    memory = killers.KillMemory(tmp_path)
    memory.keep_splits({function: {"head": ["fast"], "slices": [["a"], ["b"], ["c"]], "costs": [1.0] * 3}})
    durations = {"fast": 1.0, "a": 150.0, "b": 150.0, "c": 150.0}
    split = measured.measured_splits(
        [f"{function}__mutmut_1"], [{"tests": {function: nodes}, "durations": durations}], 2, memory
    )
    assert split[function]["slices"] == [["a", "c"], ["b"]]
    memory.keep_splits({function: {"head": ["fast"], "slices": [["a"], ["b", "c"]], "costs": [1.0] * 2}})
    split = measured.measured_splits(
        [f"{function}__mutmut_1"], [{"tests": {function: nodes}, "durations": durations}], 2, memory
    )
    assert split[function]["slices"] == [["a"], ["b", "c"]]
    assert split[function]["costs"] == pytest.approx(
        [plan.MUTANT_SECONDS + 1.25 * (1.0 + 150.0), plan.MUTANT_SECONDS + 1.25 * (1.0 + 300.0)]
    )
    names = [f"{function}__mutmut_{index}" for index in (1, 2)]
    planned = measured.measured_plan([(names, [{"tests": {function: nodes}, "durations": durations}])], memory, 2)
    assert planned["splits"][function]["slices"] == [["a"], ["b", "c"]]


def test_a_mutant_with_a_recorded_killer_costs_that_test_and_one_without_keeps_its_traced_sum(tmp_path):
    from types import SimpleNamespace

    from scripts.ci_mutation.killers import KillMemory
    from scripts.ci_mutation.measured import measured_costs

    memory = KillMemory(tmp_path / "killers")
    killers = {"x_f": "fast", "x_gone": "dropped", "x_new": "unmeasured"}
    for function, killer in killers.items():
        memory.mutant = f"scripts.sample.{function}__mutmut_1"
        memory.pytest_runtest_logreport(SimpleNamespace(failed=True, nodeid=killer))
    names = [
        "scripts.sample.x_f__mutmut_2",
        "scripts.sample.x_g__mutmut_1",
        "scripts.sample.x_gone__mutmut_3",
        "scripts.sample.x_new__mutmut_2",
    ]
    results = [
        {
            "tests": {
                "scripts.sample.x_f": ["fast", "slow"],
                "scripts.sample.x_g": ["fast", "slow"],
                "scripts.sample.x_gone": ["fast", "slow"],
                "scripts.sample.x_new": ["fast", "unmeasured"],
            },
            "durations": {"fast": 2.0, "slow": 200.0},
        }
    ]
    traced = 5.6 + 1.25 * 202.0
    # A killer the stats never timed costs as much as the slowest timed test.
    unmeasured = 5.6 + 1.25 * 200.0
    assert measured_costs(names, results, memory) == pytest.approx(
        {names[0]: 8.1, names[1]: traced, names[2]: traced, names[3]: unmeasured}
    )
    assert measured_costs(names, results) == pytest.approx(
        {**dict.fromkeys(names[:3], traced), names[3]: 5.6 + 1.25 * 202.0}
    )


def test_a_mutant_without_a_killer_costs_the_direct_tests_it_runs_first_and_one_without_them_its_traced_sum():
    from scripts.ci_mutation.measured import measured_costs, measured_plan

    names = ["scripts.sample.x_f__mutmut_1", "scripts.sample.x_g__mutmut_1", "scripts.other.x_h__mutmut_1"]
    sample = ["tests/test_sample.py::test_f[1]", "tests/test_sample.py::test_g", "tests/test_sample.py::test_h"]
    results = [
        {
            "tests": {
                "scripts.sample.x_f": [*sample, "tests/test_tick.py::test_slow"],
                "scripts.sample.x_g": ["tests/test_tick.py::test_slow", "tests/test_tick.py::test_other"],
                "scripts.other.x_h": [sample[0], "tests/test_tick.py::test_slow"],
            },
            "durations": {
                sample[0]: 2.0,
                sample[1]: 18.0,
                sample[2]: 30.0,
                "tests/test_tick.py::test_slow": 50.0,
                "tests/test_tick.py::test_other": 6.0,
            },
        }
    ]
    direct = {"scripts.sample.": ["tests/test_sample.py::test_f", sample[1], sample[2]], "scripts.other.": []}
    expected = {names[0]: 5.6 + 1.25 * 20.0, names[1]: 5.6 + 1.25 * 56.0, names[2]: 5.6 + 1.25 * 52.0}
    assert measured_costs(names, results, direct=direct) == pytest.approx(expected)
    assert measured_plan([(names, results)], direct=direct)["costs"] == pytest.approx(expected)
    assert measured_costs(names[:1], results) == pytest.approx({names[0]: 5.6 + 1.25 * 100.0})
    importing = {"scripts.other.": ["tests/test_sample.py"]}
    assert measured_costs(names[2:], results, direct=importing) == pytest.approx({names[2]: 5.6 + 1.25 * 2.0})
    untimed = [{**results[0], "tests": {"scripts.other.x_h": ["tests/test_sample.py::test_new"]}}]
    assert measured_costs(names[2:], untimed, direct=importing) == pytest.approx({names[2]: 5.6 + 1.25 * 50.0})
    alone = {"scripts.sample.": [sample[2]]}
    assert measured_costs(names[:1], results, direct=alone) == pytest.approx({names[0]: 5.6 + 1.25 * 30.0})


def test_refinement_prices_mutants_from_killers_kept_beside_the_shared_stats(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from scripts.ci_mutation import measured
    from scripts.ci_mutation.killers import KillMemory
    from scripts.ci_mutation.stats import SharedStats, stats_key, write_part

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("mutmut.configuration._config", None)
    _project(tmp_path, {})
    (tmp_path / "sample.py").write_text("def outer(value):\n    return value + 1\n")
    selected = {"sample.py": ({2}, ["tests/test_sample.py"])}
    stats = SharedStats(tmp_path / "stats", "head")
    key = stats_key(stats.head, selected)
    results = [{"tests": {"sample.x_outer": ["fast", "slow"]}, "durations": {"fast": 2.0, "slow": 100.0}}]
    write_part(stats.group(0).folder / "part-0.json", key, (0, 1), results)
    traced = measured.refine_plan(tmp_path, selected, stats)["costs"]
    memory = KillMemory(stats.folder / "killers")
    memory.mutant = next(iter(traced))
    memory.pytest_runtest_logreport(SimpleNamespace(failed=True, nodeid="fast"))
    killed = measured.refine_plan(tmp_path, selected, stats)["costs"]
    assert traced
    assert set(killed) == set(traced)
    assert list(traced.values()) == pytest.approx([5.6 + 1.25 * 102.0] * len(traced))
    assert list(killed.values()) == pytest.approx([8.1] * len(killed))


def test_measured_costs_price_tests_by_the_cpu_their_contended_walls_took():
    from scripts.ci_mutation.measured import measured_costs, measured_splits

    name = "scripts.sample.x_f__mutmut_1"
    tests = {"scripts.sample.x_f": ["a", "b"]}
    contended = 5.6 + 1.25 * (30.0 + 40.0) / 3
    results = [
        {"tests": tests, "durations": {"a": 30.0}, "cpu": 10.0},
        {"tests": {}, "durations": {"b": 40.0}, "cpu": 10.0},
        {"tests": {}, "durations": {"c": 20.0}, "cpu": 10.0},
    ]
    assert measured_costs([name], results) == pytest.approx({name: contended})
    cached = [{**result, "cpu": cpu} for result, cpu in zip(results, (15.0, 5.0, 5.0), strict=True)]
    cached += [{"tests": {}, "durations": {"c": 2.0}, "cpu": 5.0}, {"tests": {}, "durations": {}, "cpu": 4.0}]
    assert measured_costs([name], cached) == pytest.approx({name: contended})
    uncontended = [{"tests": tests, "durations": {"a": 3.0, "b": 4.0}, "cpu": 10.0}]
    assert measured_costs([name], uncontended) == pytest.approx({name: 5.6 + 1.25 * 7.0})
    quick = [{"tests": tests, "durations": {"a": 0.3, "b": 0.3}, "cpu": 0.2}]
    assert measured_costs([name], quick) == pytest.approx({name: 5.6 + 1.25 * 0.2})
    untimed = [{"tests": tests, "durations": {"a": 30.0, "b": 40.0}}]
    assert measured_costs([name], untimed) == pytest.approx({name: 5.6 + 1.25 * 70.0})
    long = [{"tests": tests, "durations": {"a": 300.0, "b": 300.0}, "cpu": 200.0}]
    assert measured_splits([name], long) == {}
    assert measured_splits([name], [{**long[0], "cpu": 600.0}])["scripts.sample.x_f"]["head"] == ["a"]


def test_expensive_mutants_are_balanced_before_cheap_names_and_totals_are_preserved():
    from scripts.ci_mutation.measured import plan_shards

    plan = plan_shards({"a": 1, "b": 1, "c": 1, "z": 9}, target=2)
    assert plan == {
        "shards": 2,
        "assignments": {"z": 0, "a": 1, "b": 1, "c": 1},
        "costs": {"a": 1, "b": 1, "c": 1, "z": 9},
        "units": "worker seconds",
        "estimated_worker_seconds": 12,
        "shard_worker_seconds": [9, 3],
        "workers": 4,
        "splits": {},
    }
    assert plan_shards({"a": 480, "b": 481})["shards"] == 2
    assert plan_shards({str(i): 1000 for i in range(11)})["shards"] == 10


def test_a_plan_whose_estimate_exceeds_the_shard_budget_at_the_limit_gets_more_shards(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.ci_mutation.measured import MAX_SHARD_CEILING, SHARD_SETUP_SECONDS, plan_shards, shard_capacity

    monkeypatch.setenv("MUTATION_SHARD_CPU_QUOTA", "3")
    assert SHARD_SETUP_SECONDS == 180.0
    assert shard_capacity(3, 1080) == 3 * (1080 - 180) == 2700
    costs = {f"scripts.sample.x__mutmut_{index}": 160.0 for index in range(88)}
    planned = plan_shards(costs, limit=5, budget=1080)
    assert planned["shards"] == 6
    assert max(planned["shard_worker_seconds"]) == 2400 <= 3 * (1080 - 180)
    assert plan_shards({str(index): 5000 for index in range(5)}, budget=1080)["shards"] == 5
    assert (
        plan_shards({str(index): 5000 for index in range(90)}, limit=5, budget=1080)["shards"]
        == MAX_SHARD_CEILING
        == 48
    )
    assert plan_shards({"a": 5000, "b": 5000}, budget=1080)["shards"] == 2
    assert plan.shard_count(3 * 900 * 5, 500, 120, 5) == 5
    assert plan.shard_count(3 * 900 * 5 + 1, 500, 120, 5) == 6
    assert plan.shard_count(3 * 900 * 8, 6, 120, 5) == 6
    assert plan.shard_count(3 * 1080 * 100, 500, 120, 5) == MAX_SHARD_CEILING
    assert plan.shard_count(3 * 900 * 10, 500, 120, 5) == 10
    assert plan.shard_count(3 * 120 * 4, 500, 120, 5) == 4
    assert plan_shards({"a": 3241, "b": 1}, target=10**6, limit=1)["shards"] == 2
    assert plan_shards({"a": 2700, "b": 1, "c": 1}, target=10**6, limit=1)["shards"] == 2
    assert plan_shards({"a": 2701, "b": 1, "c": 1}, target=10**6, limit=1)["shards"] == 3
    uneven = plan_shards({"a": 2000, "b": 2000, "c": 2000, "d": 1500}, target=10**6, limit=1)
    assert uneven["shards"] == 4 and max(uneven["shard_worker_seconds"]) == 2000
    roomy = plan_shards({str(index): 1000 for index in range(11)}, target=10**6, limit=1, budget=2180)
    assert roomy["shards"] == 2
    assert plan_shards({str(index): 1000 for index in range(11)}, target=10**6, limit=1, budget=2000)["shards"] == 3


def test_a_plan_over_the_runner_pool_grades_every_mutant_in_a_second_wave(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.ci_mutation.measured import BATCH_RUNNERS, budget_overrun, plan_shards, shard_capacity

    monkeypatch.setenv("MUTATION_SHARD_CPU_QUOTA", "3")
    costs = {f"scripts.sample.x__mutmut_{index}": 170.0 for index in range(200)}
    planned = plan_shards(costs, limit=BATCH_RUNNERS, budget=1080)
    assert planned["estimated_worker_seconds"] == 34000 > BATCH_RUNNERS * shard_capacity(3, 1080) == 32400
    assert planned["shards"] == 14 > BATCH_RUNNERS
    assert sorted(planned["assignments"]) == sorted(costs)
    assert set(planned["assignments"].values()) == set(range(14))
    assert max(planned["shard_worker_seconds"]) == 2550
    assert budget_overrun(planned, 1080) == ""


@pytest.mark.feature("mutation-planner-runner-waves")
def test_a_plan_past_two_waves_gets_more_waves_instead_of_a_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.ci_mutation.measured import budget_overrun, plan_shards

    monkeypatch.setenv("MUTATION_SHARD_CPU_QUOTA", "3")
    costs = {f"scripts.sample.x__mutmut_{index}": 1350.0 for index in range(60)}
    planned = plan_shards(costs, limit=5, budget=1080)
    assert planned["shards"] == 30 > plan.BATCH_RUNNERS * 2 == 24
    assert planned["shards"] <= plan.MAX_SHARD_CEILING == 48
    assert max(planned["shard_worker_seconds"]) == 2700
    assert budget_overrun(planned, 1080) == ""


@pytest.mark.feature("mutation-planner-runner-waves")
def test_a_plan_past_the_maximum_wave_count_still_refuses_without_telling_anyone_to_split(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.ci_mutation.measured import budget_overrun, plan_shards

    monkeypatch.setenv("MUTATION_SHARD_CPU_QUOTA", "3")
    costs = {f"scripts.sample.x__mutmut_{index}": 1350.0 for index in range(100)}
    planned = plan_shards(costs, limit=5, budget=1080)
    assert planned["shards"] == plan.MAX_SHARD_CEILING == 48
    assert max(planned["shard_worker_seconds"]) == 4050
    overrun = budget_overrun(planned, 1080)
    assert overrun == (
        "The slowest mutation shard needs 4050 worker seconds, 1350 seconds on 3 workers, against the 1080"
        " second shard budget less 180 seconds of setup. The change needs 135000 worker seconds and 48 shards"
        " in 4 waves of 12 runners hold at most 129600. Never split the delivery: send it to the"
        " master."
    )
    assert "split" not in overrun.replace("Never split the delivery: send it to the master.", "")


@pytest.mark.feature("mutation-planner-batch-runner-pool")
def test_the_planner_sizes_shards_and_waves_by_the_batch_runner_pool() -> None:
    from scripts.ci_mutation import measured

    assert plan.BATCH_RUNNERS == 12
    assert plan.MAX_SHARD_CEILING == plan.MAX_RUNNER_WAVES * plan.BATCH_RUNNERS
    assert measured.stage_wall(plan.BATCH_RUNNERS, [0.0]) == plan.SHARD_SETUP_SECONDS
    assert measured.stage_wall(plan.BATCH_RUNNERS + 1, [0.0]) == 2 * plan.SHARD_SETUP_SECONDS
    assert plan.shard_count(10**9, 10**6, 240, plan.BATCH_RUNNERS) == plan.MAX_SHARD_CEILING


def test_a_mutant_whose_tests_outlast_one_slice_runs_the_fast_head_with_each_slice_on_its_own_shard():
    from scripts.ci_mutation.measured import HEAD_SECONDS, SLICE_SECONDS, measured_costs, measured_splits, plan_shards

    slow = [f"tests/test_s.py::t{i}" for i in range(30)]
    fast = [f"tests/test_f.py::t{i}" for i in range(10)]
    durations = {**dict.fromkeys(slow, 20.0), **dict.fromkeys(fast, 1.0), "tests/test_c.py::t": 1.0}
    results = [
        {
            "tests": {"scripts.sample.x_heavy": [*slow, *fast], "scripts.sample.x_light": ["tests/test_c.py::t"]},
            "durations": durations,
        }
    ]
    names = [f"scripts.sample.x_heavy__mutmut_{i}" for i in range(3)] + ["scripts.sample.x_light__mutmut_1"]
    splits = measured_splits(names, results, limit=10)
    assert list(splits) == ["scripts.sample.x_heavy"]
    split = splits["scripts.sample.x_heavy"]
    assert split["head"] == sorted(fast) and sum(durations[test] for test in split["head"]) <= HEAD_SECONDS
    assert len(split["slices"]) == 5 == -(-600 // SLICE_SECONDS)
    tail = [test for chosen in split["slices"] for test in chosen]
    assert sorted(tail) == sorted(slow) and len(tail) == len(set(tail))
    assert all(sum(durations[test] for test in chosen) == 120.0 for chosen in split["slices"])
    plan = plan_shards(measured_costs(names, results), splits=splits)
    assert plan["splits"] == splits
    for name in names[:3]:
        assert sorted(plan["assignments"][name]) == sorted(set(plan["assignments"][name]))
        assert len(plan["assignments"][name]) == 5
        assert plan["costs"][name] == pytest.approx(sum(split["costs"]))
    assert isinstance(plan["assignments"]["scripts.sample.x_light__mutmut_1"], int)
    assert plan["shards"] >= 5
    assert max(plan["shard_worker_seconds"]) - min(plan["shard_worker_seconds"]) <= max(split["costs"])
    assert len(measured_splits(names, results, limit=3)["scripts.sample.x_heavy"]["slices"]) == 3
    assert measured_splits(["scripts.sample.x_light__mutmut_1"], results) == {}


def test_the_head_takes_the_fastest_tests_to_its_budget_and_slices_balance_the_rest_by_duration():
    from scripts.ci_mutation.measured import split_tests

    seconds = {"h1": 5.0, "h2": 5.0, "h3": 10.0, "a4": 100.0, "a3": 60.0, "a2": 50.0, "a1": 30.0}
    assert split_tests(set(seconds), seconds, 10) == {
        "head": ["h1", "h2", "h3"],
        "slices": [["a1", "a4"], ["a2", "a3"]],
        "costs": [pytest.approx(5.6 + 1.25 * 150), pytest.approx(5.6 + 1.25 * 130)],
        "head_seconds": 20.0,
    }
    assert split_tests(set(seconds) - {"a1", "a2", "a3"}, seconds, 10) is None
    over = split_tests({"a4", "a3", "a2"}, seconds, 10)
    assert over is not None and over["head"] == ["a2"]


def test_the_head_takes_the_direct_tests_of_a_changed_line_first_within_its_budget():
    from scripts.ci_mutation.measured import split_tests

    seconds = {"h1": 5.0, "h2": 5.0, "h3": 10.0, "d1[x]": 15.0, "d2": 40.0, "a3": 60.0, "a2": 50.0, "a1": 30.0}
    split = split_tests(set(seconds), seconds, 10, {"d1", "d2"})
    assert split is not None
    assert split["head"] == ["d1[x]", "h1"]
    assert sorted([*split["head"], *(node for chosen in split["slices"] for node in chosen)]) == sorted(seconds)
    assert split["costs"] == pytest.approx(
        [5.6 + 1.25 * (20.0 + sum(seconds[node] for node in chosen)) for chosen in split["slices"]]
    )
    assert split_tests(set(), seconds, 10, {"d1"}) is None
    late = {"z1": 30.0, "a2": 60.0, "a3": 70.0}
    for direct in ({"a3"}, {"d1"}):
        fallback = split_tests(set(late), late, 10, direct)
        assert fallback is not None and fallback["head"] == ["z1"]


def test_a_kept_split_whose_head_lacks_a_fitting_direct_test_is_cut_again(tmp_path):
    from scripts.ci_mutation import killers, measured

    function = "scripts.sample.x_f"
    nodes = ["fast", "a", "b", "c[p[1]]"]
    durations = {"fast": 1.0, "a": 150.0, "b": 150.0, "c[p[1]]": 19.5}
    memory = killers.KillMemory(tmp_path)
    memory.keep_splits({function: {"head": ["fast"], "slices": [["a", "c[p[1]]"], ["b"]], "costs": [1.0] * 2}})
    results = [{"tests": {function: nodes}, "durations": durations}]
    names = [f"{function}__mutmut_1"]
    kept = {"head": ["fast"], "slices": [["a", "c[p[1]]"], ["b"]]}
    assert measured.measured_splits(names, results, 10, memory)[function].items() >= kept.items()
    split = measured.measured_splits(names, results, 10, memory, {"scripts.sample.": ["fast"]})[function]
    assert split.items() >= kept.items()
    split = measured.measured_splits(names, results, 10, memory, {"scripts.sample.": ["c"]})[function]
    assert split["head"] == ["c[p[1]]"]
    assert sorted(node for chosen in split["slices"] for node in chosen) == ["a", "b", "fast"]


def test_splits_cover_untimed_tests_cap_at_ten_slices_and_reach_the_refined_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.ci_mutation import measured
    from scripts.ci_mutation.stats import SharedStats, stats_key, write_part

    monkeypatch.setenv("MUTATION_SHARD_CPU_QUOTA", "4")
    nodes = [f"tests/test_sample.py::t{i:02}" for i in range(13)]
    results = [{"tests": {"scripts.sample.x_f": nodes}, "durations": dict.fromkeys(nodes[:12], 130.0)}]
    names = ["scripts.sample.x_f__mutmut_1"]
    split = measured.measured_splits(names, results)["scripts.sample.x_f"]
    assert len(split["slices"]) == 10
    assert sorted([*split["head"], *(node for chosen in split["slices"] for node in chosen)]) == nodes
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("mutmut.configuration._config", None)
    _project(tmp_path, {})
    (tmp_path / "scripts/sample.py").write_text("def f(a, b):\n    return a - b + 1 - 2 + 3 - 4 + 5\n")
    selected = {"scripts/sample.py": ({2}, ["tests/test_sample.py"])}
    stats = SharedStats(tmp_path / "stats", "head")
    write_part(stats.group(0).folder / "part-0.json", stats_key("head", selected), (0, 1), results)
    refined = measured.refine_plan(tmp_path, selected, stats)
    assert list(refined["splits"]) == ["scripts.sample.x_f"]
    assert len(refined["assignments"]) >= 10 and refined["shards"] == 13
    assert max(refined["shard_worker_seconds"]) <= 4 * 1080
    assert all(len(shards) == 10 for shards in refined["assignments"].values())


def test_the_refined_plan_heads_each_split_with_the_planned_direct_tests(tmp_path, monkeypatch):
    from scripts.ci_mutation import measured
    from scripts.ci_mutation.stats import SharedStats, stats_key, write_part

    nodes = [f"tests/test_sample.py::t{i:02}" for i in range(13)]
    durations = {**dict.fromkeys(nodes, 130.0), nodes[0]: 1.0, nodes[1]: 5.0, nodes[12]: 15.0}
    results = [{"tests": {"scripts.sample.x_f": nodes}, "durations": durations}]
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("mutmut.configuration._config", None)
    _project(tmp_path, {})
    (tmp_path / "scripts/sample.py").write_text("def f(a, b):\n    return a - b + 1 - 2 + 3 - 4 + 5 - 6\n")
    selected = {"scripts/sample.py": ({2}, ["tests/test_sample.py"])}
    stats = SharedStats(tmp_path / "stats", "head")
    write_part(stats.group(0).folder / "part-0.json", stats_key("head", selected), (0, 1), results)
    assert measured.refine_plan(tmp_path, selected, stats)["splits"]["scripts.sample.x_f"]["head"] == nodes[:2]
    (tmp_path / ".mutation-direct.json").write_text(json.dumps({"scripts/sample.py": [nodes[12]]}))
    refined = measured.refine_plan(tmp_path, selected, stats)
    assert refined["splits"]["scripts.sample.x_f"]["head"] == [nodes[0], nodes[12]]


def test_each_unit_of_a_split_whose_head_holds_direct_tests_costs_those_direct_tests():
    from scripts.ci_mutation.measured import measured_plan

    nodes = [f"tests/test_sample.py::t{i:02}" for i in range(13)]
    durations = {**dict.fromkeys(nodes, 130.0), nodes[0]: 1.0, nodes[1]: 5.0, nodes[12]: 15.0}
    results = [{"tests": {"scripts.sample.x_f": nodes}, "durations": durations}]
    names = [f"scripts.sample.x_f__mutmut_{index}" for index in range(1, 11)]
    plain = measured_plan([(names, results)])
    assert all(cost > 100.0 for cost in plain["unit_costs"][names[0]])
    assert "first" not in plain["splits"]["scripts.sample.x_f"]
    planned = measured_plan([(names, results)], direct={"scripts.sample.": [nodes[12]]})
    split = planned["splits"]["scripts.sample.x_f"]
    assert split["head"] == [nodes[0], nodes[12]]
    assert split["first"] == pytest.approx(5.6 + 1.25 * 15.0)
    assert planned["unit_costs"][names[0]] == pytest.approx([5.6 + 1.25 * 15.0] * len(split["slices"]))
    assert planned["costs"][names[0]] == pytest.approx((5.6 + 1.25 * 15.0) * len(split["slices"]))


def test_a_change_with_fewer_mutants_than_the_limit_plans_no_more_shards_than_mutants_and_covers_every_test(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.ci_mutation.measured import measured_plan

    monkeypatch.setenv("MUTATION_SHARD_CPU_QUOTA", "4")
    nodes = [f"tests/test_sample.py::t{i:02}" for i in range(13)]
    results = [{"tests": {"scripts.sample.x_f": nodes}, "durations": dict.fromkeys(nodes[:12], 100.0)}]
    single = measured_plan([(["scripts.sample.x_f__mutmut_1"], results)])
    assert single["shards"] == 1 and single["assignments"] == {"scripts.sample.x_f__mutmut_1": 0}
    assert not single["splits"]
    for count, shards in ((2, 2), (3, 3), (10, 10), (11, 10)):
        names = [f"scripts.sample.x_f__mutmut_{i}" for i in range(1, count + 1)]
        plan = measured_plan([(names, results)])
        assert plan["shards"] == shards
        assert all(sorted(plan["assignments"][name]) == list(range(shards)) for name in names)
        split = plan["splits"]["scripts.sample.x_f"]
        assert sorted([*split["head"], *(node for chosen in split["slices"] for node in chosen)]) == nodes
    assert measured_plan([])["shards"] == 1


@pytest.mark.feature("mutation-replan-names-untested-functions")
def test_the_measured_plan_lists_each_function_no_test_calls_in_process_once_in_name_order() -> None:
    from scripts.ci_mutation.measured import measured_plan

    sample = [{"tests": {"scripts.sample.x_f": ["tests/test_sample.py::t"]}, "durations": {}}]
    other = [{"tests": {"scripts.other.x_g": ["tests/test_other.py::t"]}, "durations": {}}]
    names = [
        "scripts.sample.x_z__mutmut_1",
        "scripts.sample.x_f__mutmut_1",
        "scripts.sample.x_a__mutmut_2",
        "scripts.sample.x_a__mutmut_1",
    ]
    groups = [(names, sample), (["scripts.other.x_h__mutmut_1", "scripts.other.x_g__mutmut_1"], other)]
    assert measured_plan(groups)["untested"] == ["scripts.other.x_h", "scripts.sample.x_a", "scripts.sample.x_z"]
    assert measured_plan([(names[1:2], sample)])["untested"] == []


@pytest.mark.feature("mutation-replan-names-untested-functions")
def test_mutants_no_test_calls_do_not_refuse_a_plan_since_mutmut_runs_nothing_for_them() -> None:
    from scripts.ci_mutation.measured import budget_overrun, measured_plan

    called = [f"scripts.sample.x_f__mutmut_{index}" for index in range(10)]
    uncalled = [f"scripts.sample.x_main__mutmut_{index}" for index in range(909)]
    results = [{"tests": {"scripts.sample.x_f": ["tests/test_sample.py::t"]}, "durations": {}}]
    results[0]["durations"] = {"tests/test_sample.py::t": 300.0}
    plan = measured_plan([(called + uncalled, results)])
    assert plan["untested"] == ["scripts.sample.x_main"]
    assert plan["assignments"].keys() == {*called, *uncalled}
    assert {plan["costs"][name] for name in uncalled} == {5.6}
    assert {plan["costs"][name] for name in called} == {380.6}
    assert budget_overrun(plan, 1080) == ""


def test_each_unit_runs_the_head_and_its_own_slice_and_only_on_its_shard(tmp_path, monkeypatch):
    from scripts.ci_mutation.mutant_shards import (
        shard_names,
        shard_tests,
        split_names,
        unit_cost,
        unit_count,
        unit_tests,
    )

    monkeypatch.chdir(tmp_path)
    split = {"head": ["h"], "slices": [["a"], ["b"]], "costs": [3.0, 4.0]}
    plan = {
        "shards": 3,
        "assignments": {"scripts.s.x_f__mutmut_1": [2, 0], "scripts.s.x_g__mutmut_1": 1},
        "costs": {"scripts.s.x_f__mutmut_1": 7.0, "scripts.s.x_g__mutmut_1": 5.0},
        "splits": {"scripts.s.x_f": split},
    }
    name = "scripts.s.x_f__mutmut_1"
    assert unit_tests(plan, name, 2) == {"h", "a"}
    assert unit_tests(plan, name, 0) == {"h", "b"}
    assert unit_tests(plan, name, 1) is None
    assert unit_tests(plan, "scripts.s.x_g__mutmut_1", 1) is None
    assert (unit_cost(plan, name, 0), unit_cost(plan, name, 2), unit_cost(plan, "scripts.s.x_g__mutmut_1", 1)) == (
        4.0,
        3.0,
        5.0,
    )
    assert split_names(plan) == {name}
    assert unit_count(plan) == 3
    twice = "scripts.s.x_f__mutmut_tag__mutmut_1"
    nested = {"assignments": {twice: [0, 1]}, "splits": {"scripts.s.x_f__mutmut_tag": split}}
    assert (unit_tests(nested, twice, 1), unit_cost(nested, twice, 1)) == ({"h", "b"}, 4.0)
    assert shard_tests(["h", "a", "b"], name, 0) == ["h", "a", "b"]
    (tmp_path / "shard-plan.json").write_text(json.dumps(plan))
    assert [shard_names(plan["assignments"], (index, 3)) for index in range(3)] == [
        {name},
        {"scripts.s.x_g__mutmut_1"},
        {name},
    ]
    assert shard_tests(["b", "h", "a"], name, 0) == ["b", "h"]
    assert shard_tests(["b", "h", "a"], name, 2) == ["h", "a"]
    assert shard_tests(["b", "a"], "scripts.s.x_g__mutmut_1", 1) == ["b", "a"]
    assert shard_tests(["b", "a"], None, 0) == ["b", "a"]


@pytest.mark.parametrize("args", [[], ["--bases", "base"], ["--stats", "stats"]])
def test_measured_cli_requires_bases_and_statistics(monkeypatch, args):
    from scripts.ci_mutation import measured

    monkeypatch.setattr("sys.argv", ["measured", *args])
    with pytest.raises(SystemExit) as error:
        measured.main()
    assert error.value.code == 2


@pytest.mark.parametrize(
    ("splits", "early", "flag"),
    [
        ({}, {}, "false"),
        ({"scripts.sample.x_f": {"head": ["early"]}}, {}, "true\nprobe_shards=[0, 1]"),
        ({"scripts.sample.x_f": {"head": ["early"]}}, {"probe_shards": 3}, "true\nprobe_shards=[0, 1, 2]"),
    ],
)
def test_measured_cli_asks_for_early_probes_only_when_a_mutant_is_split(tmp_path, monkeypatch, splits, early, flag):
    from scripts.ci_mutation import measured

    monkeypatch.chdir(tmp_path)
    folder = tmp_path / "stats"
    folder.mkdir()
    output = tmp_path / "github-output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setattr(measured, "discover_changes", lambda *args: {})
    monkeypatch.setattr(measured.subprocess, "check_output", lambda *args, **kwargs: "revision\n")
    monkeypatch.setattr(
        measured,
        "refine_plan",
        lambda *args: {
            "estimated_worker_seconds": 1.0,
            "shards": 2,
            "assignments": {},
            "splits": splits,
            "shard_worker_seconds": [0.5, 0.5],
            "workers": 3,
            **early,
        },
    )
    monkeypatch.setattr("sys.argv", ["measured", "--bases", "base", "--stats", str(folder)])
    assert measured.main() == 0
    assert output.read_text() == f"shards=[0, 1]\nprobe={flag}\n"


def _measured_plan_cli(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    loads: list[float],
    budget: int | None,
    costs: dict[str, float] | None = None,
    splits: dict[str, object] | None = None,
) -> tuple[int, Path, Path]:
    from scripts.ci_mutation import measured

    monkeypatch.chdir(tmp_path)
    folder = tmp_path / "stats"
    folder.mkdir()
    output = tmp_path / "github-output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setattr(measured, "discover_changes", lambda *args: {})
    monkeypatch.setattr(measured.subprocess, "check_output", lambda *args, **kwargs: "revision\n")
    planned = {
        "estimated_worker_seconds": sum(loads),
        "shards": len(loads),
        "assignments": {},
        "costs": costs or {"scripts.sample.x__mutmut_1": 10.0},
        "splits": splits or {},
        "shard_worker_seconds": loads,
        "workers": 3,
        **({"probe_shards": 2} if splits else {}),
    }
    monkeypatch.setattr(measured, "refine_plan", lambda *args: planned)
    budget_args = [] if budget is None else ["--budget", str(budget)]
    monkeypatch.setattr("sys.argv", ["measured", "--bases", "base", "--stats", str(folder), *budget_args])
    return measured.main(), folder, output


def test_measured_cli_fails_at_plan_time_when_the_shard_ceiling_cannot_fit_the_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    status, folder, output = _measured_plan_cli(tmp_path, monkeypatch, [31000.0] * 10, None)
    text = capsys.readouterr().out
    assert status == 1
    assert json.loads((folder / "plan.json").read_text())["shard_worker_seconds"] == [31000.0] * 10
    assert not output.exists()
    assert (
        "::error title=Mutation plan over budget::The slowest mutation shard needs 31000 worker seconds,"
        " 10333 seconds on 3 workers, against the 1080 second shard budget less 180 seconds of setup. The change"
        " needs 310000 worker seconds and 48 shards in 4 waves of 12 runners hold at most 129600. Never split the"
        " delivery: send it to the master." in text
    )


def test_measured_cli_names_a_mutant_that_no_shard_can_hold_instead_of_asking_for_pull_requests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    costs = {"scripts.sample.x__mutmut_1": 2701.0, "scripts.sample.x__mutmut_2": 10.0}
    status, _, output = _measured_plan_cli(tmp_path, monkeypatch, [2701.0, 10.0], None, costs)
    text = capsys.readouterr().out
    assert status == 1
    assert not output.exists()
    assert (
        "::error title=Mutation plan over budget::Mutant scripts.sample.x__mutmut_1 alone needs 2701 worker"
        " seconds on one shard, against the 1080 second shard budget less 180 seconds of setup, so no shard"
        " count can grade it; shorten the tests that cover it." in text
    )
    assert "pull requests." not in text


def test_measured_cli_leaves_the_budget_to_the_replan_when_split_mutants_reach_the_early_stage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    splits: dict[str, object] = {"scripts.sample.x": {"head": ["fast"], "slices": [["slow"]], "costs": [31000.0]}}
    status, folder, output = _measured_plan_cli(tmp_path, monkeypatch, [31000.0] * 10, None, splits=splits)
    text = capsys.readouterr().out
    assert status == 0
    assert json.loads((folder / "plan.json").read_text())["splits"] == splits
    assert "::error" not in text
    assert "Before the early stage: The slowest mutation shard" in text
    assert output.read_text() == (
        f"shards={json.dumps(list(range(10)))}\nprobe=true\nprobe_shards={json.dumps([0, 1])}\n"
    )


def test_measured_cli_still_refuses_a_mutant_no_shard_can_hold_when_split_mutants_reach_the_early_stage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    splits: dict[str, object] = {"scripts.sample.y": {"head": ["fast"], "slices": [["slow"]], "costs": [10.0]}}
    costs = {"scripts.sample.x__mutmut_1": 2701.0, "scripts.sample.x__mutmut_2": 10.0}
    status, _, output = _measured_plan_cli(tmp_path, monkeypatch, [2701.0, 10.0], None, costs, splits=splits)
    text = capsys.readouterr().out
    assert status == 1
    assert not output.exists()
    assert "::error title=Mutation plan over budget::Mutant scripts.sample.x__mutmut_1 alone" in text


def test_a_split_mutant_overruns_alone_only_when_one_of_its_units_outgrows_a_shard() -> None:
    from scripts.ci_mutation.measured import budget_overrun

    planned = {
        "costs": {"scripts.sample.x__mutmut_1": 3000.0, "scripts.sample.x__mutmut_2": 100.0},
        "estimated_worker_seconds": 3100.0,
        "shard_worker_seconds": [2800.0, 300.0],
        "workers": 3,
    }
    split = budget_overrun({**planned, "unit_costs": {"scripts.sample.x__mutmut_1": [2000.0, 1000.0]}}, 1080)
    assert split.startswith("The slowest mutation shard needs 2800 worker seconds")
    assert split.endswith("hold at most 129600. Never split the delivery: send it to the master.")
    fits = budget_overrun({**planned, "unit_costs": {"scripts.sample.x__mutmut_1": [2700.0, 300.0]}}, 1080)
    assert fits.startswith("The slowest mutation shard needs 2800 worker seconds")
    whole = budget_overrun({**planned, "unit_costs": {"scripts.sample.x__mutmut_1": [2701.0, 299.0]}}, 1080)
    assert whole.startswith("Mutant scripts.sample.x__mutmut_1 alone needs 2701 worker seconds on one shard")
    assert budget_overrun(planned, 1080).startswith("Mutant scripts.sample.x__mutmut_1 alone needs 3000")


@pytest.mark.feature("mutation-replan-names-untested-functions")
def test_a_refusal_names_the_functions_no_test_calls_in_process_with_their_mutants_and_worker_seconds() -> None:
    from scripts.ci_mutation.measured import budget_overrun

    planned = {
        "costs": {
            "scripts.sample.x__mutmut_1": 3000.0,
            "scripts.sample.y__mutmut_1": 100.0,
            "scripts.sample.y__mutmut_2": 50.4,
            "scripts.sample.z__mutmut_1": 25.0,
            "scripts.sample.w__mutmut_1": 5.0,
        },
        "estimated_worker_seconds": 3180.4,
        "shard_worker_seconds": [2800.0, 380.4],
        "workers": 3,
        "untested": ["scripts.sample.y", "scripts.sample.z"],
    }
    named = (
        " Functions no test calls in process hold 3 of the change's 5 mutants and 175 of its 3180 worker seconds:"
        " scripts.sample.y, scripts.sample.z."
    )
    alone = budget_overrun(planned, 1080)
    assert alone.startswith("Mutant scripts.sample.x__mutmut_1 alone needs 3000 worker seconds on one shard")
    assert alone.endswith("shorten the tests that cover it." + named)
    split = budget_overrun({**planned, "unit_costs": {"scripts.sample.x__mutmut_1": [2000.0, 1000.0]}}, 1080)
    assert split.startswith("The slowest mutation shard needs 2800 worker seconds")
    assert split.endswith("Never split the delivery: send it to the master." + named)
    assert budget_overrun({**planned, "untested": []}, 1080).endswith("shorten the tests that cover it.")
    assert budget_overrun({**planned, "shard_worker_seconds": [2700.0, 480.4]}, 1080) == ""


@pytest.mark.feature("mutation-replan-all-killed-plan")
def test_a_plan_the_probe_killed_whole_passes_even_when_the_probe_left_less_budget_than_setup() -> None:
    from scripts.ci_mutation.measured import budget_overrun

    killed = {
        "costs": {"scripts.sample.x__mutmut_1": 0.0, "scripts.sample.x__mutmut_2": 0.0},
        "estimated_worker_seconds": 0.0,
        "shard_worker_seconds": [0.0],
        "workers": 4,
    }
    assert budget_overrun(killed, 138) == ""
    survivor = {**killed, "costs": {"scripts.sample.x__mutmut_1": 1.0}, "shard_worker_seconds": [1.0]}
    assert budget_overrun(survivor, 138) == (
        "Mutant scripts.sample.x__mutmut_1 alone needs 1 worker seconds on one shard, against the 138 second shard"
        " budget less 180 seconds of setup, so no shard count can grade it; shorten the tests that cover it."
    )


@pytest.mark.parametrize(
    ("loads", "budget", "status"), [([2700.0, 10.0], None, 0), ([2701.0, 10.0], None, 1), ([2700.0, 10.0], 1079, 1)]
)
def test_measured_cli_gates_a_shard_against_its_budget_less_setup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    loads: list[float],
    budget: int | None,
    status: int,
) -> None:
    result, _, output = _measured_plan_cli(tmp_path, monkeypatch, loads, budget)
    text = capsys.readouterr().out
    assert result == status
    assert output.exists() is (status == 0)
    assert ("Never split the delivery: send it to the master" in text) is bool(status)


@pytest.mark.parametrize("identity_only", [False, True])
def test_refinement_preserves_identity_groups_and_skips_plain_modules(tmp_path, monkeypatch, identity_only):
    from scripts.ci_mutation import measured
    from scripts.ci_mutation.stats import SharedStats, stats_key, write_part

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("mutmut.configuration._config", None)
    _project(tmp_path, {})
    directory = tmp_path / "scripts/ci_mutation"
    directory.mkdir()
    (directory / "identity.py").write_text("def f():\n    return 1\n")
    identity = {"scripts/ci_mutation/identity.py": ({2}, ["tests/test_identity.py"])}
    normal = {} if identity_only else {"scripts/sample.py": ({2}, ["tests/test_sample.py"])}
    stats = SharedStats(tmp_path / "stats", "head")
    keys = []
    for index, group in enumerate(group for group in [normal, identity] if group):
        key = stats_key("head", group)
        keys.append(key)
        write_part(stats.group(index).folder / "part-0.json", key, (0, 1), [])
    result = measured.refine_plan(
        tmp_path, {**normal, **identity, "scripts/plain.py": ({1}, ["tests/test_plain.py"])}, stats
    )
    assert result["head"] == "head"
    assert result["keys"] == keys
    assert any(name.startswith("scripts.ci_mutation.identity.") for name in result["assignments"])
    assert any(name.startswith("scripts.sample.") for name in result["assignments"]) is (not identity_only)
    assert not any(name.startswith("scripts.plain.") for name in result["assignments"])
    empty = measured.refine_plan(
        tmp_path, {"scripts/plain.py": ({1}, ["tests/test_plain.py"])}, SharedStats(tmp_path / "missing", "head")
    )
    assert empty["assignments"] == {}
    assert empty["keys"] == []


def test_refinement_names_the_file_whose_pragma_is_broken(tmp_path, monkeypatch):
    from mutmut.mutation.pragma_handling import PragmaParseError

    from scripts.ci_mutation import measured
    from scripts.ci_mutation.stats import SharedStats, stats_key, write_part

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("mutmut.configuration._config", None)
    _project(tmp_path, {})
    (tmp_path / "scripts/broken.py").write_text("# pragma: no mutate end\ndef f():\n    return 1\n")
    selected = {"scripts/broken.py": ({3}, ["tests/test_broken.py"])}
    stats = SharedStats(tmp_path / "stats", "head")
    write_part(stats.group(0).folder / "part-0.json", stats_key("head", selected), (0, 1), [])
    with pytest.raises(PragmaParseError, match="at scripts/broken.py:1"):
        measured.refine_plan(tmp_path, selected, stats)


def _git(root, *args):
    return subprocess.check_output(
        ["git", "-C", str(root), "-c", "user.name=Test", "-c", "user.email=test@example.invalid", *args],
        text=True,
    ).strip()


@pytest.mark.parametrize("stale", [False, True])
def test_measured_cli_refines_complete_statistics_and_rejects_another_head(tmp_path, monkeypatch, capsys, stale):
    from scripts.ci_mutation import measured
    from scripts.ci_mutation.stats import stats_key, write_part

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("mutmut.configuration._config", None)
    _project(tmp_path, {})
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "add", "scripts", "tests", "pyproject.toml", ".test_durations")
    _git(tmp_path, "commit", "-qm", "base")
    _git(tmp_path, "branch", "base")
    _git(tmp_path, "branch", "earlier")
    path = tmp_path / "scripts/sample.py"
    path.write_text(path.read_text().replace("return a - b", "return a + b"))
    _git(tmp_path, "add", "scripts/sample.py")
    _git(tmp_path, "commit", "-qm", "change")
    head = _git(tmp_path, "rev-parse", "HEAD")
    selected = {"scripts/sample.py": ({2}, ["tests/test_sample.py"])}
    folder = tmp_path / "stats"
    key = stats_key("other" if stale else head, selected)
    write_part(
        folder / "group-0/part-0.json",
        key,
        (0, 1),
        [{"tests": {"scripts.sample.x_f": ["test"]}, "durations": {"test": 40.0}}],
    )
    output = tmp_path / "github-output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setattr("sys.argv", ["measured", "--bases", "base,earlier", "--stats", str(folder)])
    if stale:
        with pytest.raises(ValueError, match="stats stale"):
            measured.main()
        assert not (folder / "plan.json").exists()
        assert not output.exists()
    else:
        assert measured.main() == 0
        result = json.loads((folder / "plan.json").read_text())
        assert result["head"] == head
        assert result["keys"] == [key]
        assert result["assignments"]
        assert all(name.startswith("scripts.sample.x_f__mutmut_") for name in result["assignments"])
        assert set(result["costs"].values()) == {55.6}
        assert result["units"] == "worker seconds"
        assert output.read_text() == "shards=[0]\nprobe=false\n"
        text = capsys.readouterr().out
        assert "Measured mutation worker seconds:" in text
        assert f"Measured mutation shards: 1; assigned mutants: {len(result['assignments'])}" in text


def test_every_consumer_uses_the_same_measured_assignment(tmp_path, monkeypatch):
    from scripts.ci_mutation.mutant_shards import shard_names

    monkeypatch.chdir(tmp_path)
    names = ["a", "b", "c", "d"]
    (tmp_path / "shard-plan.json").write_text(
        json.dumps({"shards": 2, "assignments": {"a": 1, "b": 1, "c": 0, "d": 1}})
    )
    assert shard_names(names, (0, 2)) == {"c"}
    assert shard_names(names[:3], (1, 2)) == {"a", "b"}
    assert shard_names(reversed(names), (1, 2)) == {"a", "b", "d"}
    with pytest.raises(ValueError, match="^measured mutation plan has a different shard count$"):
        shard_names(names, (0, 3))
    with pytest.raises(ValueError, match="missing mutant"):
        shard_names([*names, "new"], (0, 2))


@pytest.mark.parametrize("reason", ["", "over budget"])
def test_reports_distinguish_complete_survivor_grades_from_budget_exhaustion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    from scripts.ci_mutation.runner import run_gate
    from scripts.ci_mutation.stats import SharedStats

    (tmp_path / "scripts").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "scripts/sample.py").write_text("def f():\n    return 1\n")
    (tmp_path / "tests/test_sample.py").write_text("pass\n")
    stats = tmp_path / "stats"
    stats.mkdir()
    name = "scripts.sample.x_f__mutmut_1"
    (stats / "plan.json").write_text(json.dumps({"shards": 1, "assignments": {name: 0}, "costs": {name: 10}}))
    row = {"name": name, "status": "survived", "lines": [2], "fingerprint": "abc", "diff": "changed"}
    monkeypatch.setattr("scripts.ci_mutation.runner.mutate_files", lambda *args: ({"scripts/sample.py": [row]}, reason))
    report = run_gate(tmp_path, {"scripts/sample.py": {2}}, tmp_path / "output", 1080, stats=SharedStats(stats, "head"))
    assert report["failed"] is True
    assert report["shard"]["budget_seconds"] == 1080
    assert report["shard"]["expected"] == 1
    assert report["shard"]["graded"] == 1
    assert report["shard"]["complete"] is (not bool(reason))
    assert report["shard"]["budget_exhausted"] is bool(reason)
    assert report["shard"]["estimated_worker_seconds"] == 10
    assert report["shard"]["wall_seconds"] >= 0


def test_two_shards_of_one_statistics_part_measure_without_a_measured_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.ci_mutation import merge
    from scripts.ci_mutation.runner import run_gate
    from scripts.ci_mutation.stats import SharedStats

    (tmp_path / "scripts").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "scripts/sample.py").write_text("def f():\n    return 1\n")
    (tmp_path / "tests/test_sample.py").write_text("pass\n")
    stats = tmp_path / "stats"
    stats.mkdir()
    names = [f"scripts.sample.x_f__mutmut_{index}" for index in (1, 2, 3, 4)]

    def mutate(
        root: Path,
        work: Path,
        files: dict,
        deadline: float,
        shard: tuple[int, int],
        group: object,
        first: tuple[str, ...] = (),
    ) -> tuple[dict, str]:
        owned = sorted(names)[shard[0] :: shard[1]]
        meta = work / "mutants/scripts/sample.py.meta"
        meta.parent.mkdir(parents=True)
        meta.write_text(json.dumps({"exit_code_by_key": {name: 1 if name in owned else None for name in names}}))
        rows = [{"name": name, "status": "killed", "lines": [], "fingerprint": ""} for name in owned]
        return {"scripts/sample.py": rows}, ""

    monkeypatch.setattr("scripts.ci_mutation.runner.mutate_files", mutate)
    folder = tmp_path / "shards"
    for index in (0, 1):
        output = folder / f"mutation-report-{index}"
        report = run_gate(
            tmp_path, {"scripts/sample.py": {2}}, output, 1080, shard=(index, 2), stats=SharedStats(stats, "head")
        )
        assert report["shard"]["index"] == index
        assert report["shard"]["total"] == 2
        assert report["shard"]["expected"] == 2
        assert report["shard"]["graded"] == 2
        assert report["shard"]["complete"] is True
        assert report["shard"]["budget_exhausted"] is False
        assert report["shard"]["estimated_worker_seconds"] == 0.0
    monkeypatch.chdir(tmp_path)
    gate = tmp_path / "gate"
    assert merge.main([str(folder), "--prefix", "mutation-report-", "--shards", "2", "--output", str(gate)]) == 0
    assert json.loads((gate / "report.json").read_text())["failed"] is False


def test_a_shard_without_a_plan_slices_each_mutmut_run_on_its_own(tmp_path: Path) -> None:
    from scripts.ci_mutation import runner
    from scripts.ci_mutation.stats import SharedStats

    stats = tmp_path / "stats"
    stats.mkdir()
    output = tmp_path / "output"
    for run, name in (("0-a", "scripts.a.x_f__mutmut_1"), ("1-b", "scripts.b.x_f__mutmut_1")):
        meta = output / run / "mutants/scripts/sample.py.meta"
        meta.parent.mkdir(parents=True)
        meta.write_text(json.dumps({"exit_code_by_key": {name: 1}}))
    report: dict = {"files": [], "not_mutated": []}
    runner.record_shard_measurement(report, output, SharedStats(stats, "head"), 0.0, 1080, (0, 2))
    assert report["shard"]["expected"] == 2
    assert report["shard"]["graded"] == 2
    assert report["shard"]["complete"] is True


def test_a_shard_grades_its_whole_mutants_and_hands_split_units_to_the_merge(tmp_path, monkeypatch):
    from scripts.ci_mutation.runner import run_gate
    from scripts.ci_mutation.stats import SharedStats

    (tmp_path / "scripts").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "scripts/sample.py").write_text("def f():\n    return 1\n")
    (tmp_path / "tests/test_sample.py").write_text("pass\n")
    stats = tmp_path / "stats"
    stats.mkdir()
    whole, split, unchecked, killed = (f"scripts.sample.x_f__mutmut_{index}" for index in (1, 2, 3, 4))
    plan = {
        "shards": 2,
        "assignments": {whole: 1, split: [1, 0], unchecked: [0, 1], killed: [1, 0]},
        "costs": {whole: 10, split: 7, unchecked: 7, killed: 7},
        "splits": {"scripts.sample.x_f": {"head": ["h"], "slices": [["a"], ["b"]], "costs": [3, 4]}},
    }
    (stats / "plan.json").write_text(json.dumps(plan))
    rows = [
        {"name": whole, "status": "killed", "lines": [], "fingerprint": ""},
        {"name": split, "status": "survived", "lines": [2], "fingerprint": "abc", "diff": "changed"},
        {"name": unchecked, "status": "not checked", "lines": [2], "fingerprint": "def", "diff": "changed"},
        {"name": killed, "status": "killed", "lines": [], "fingerprint": ""},
    ]
    monkeypatch.setattr("scripts.ci_mutation.runner.mutate_files", lambda *args: ({"scripts/sample.py": rows}, ""))
    report = run_gate(
        tmp_path, {"scripts/sample.py": {2}}, tmp_path / "output", 1080, (1, 2), SharedStats(stats, "head")
    )
    assert report["failed"] is False
    assert report["files"][0]["counts"] == {"killed": 1}
    assert report["units"] == [{"path": "scripts/sample.py", "lines": [2], "rows": rows[1:]}]
    assert (report["shard"]["expected"], report["shard"]["graded"]) == (4, 3)
    assert report["shard"]["estimated_worker_seconds"] == 20


@pytest.mark.parametrize(
    ("seconds", "mutants", "expected"),
    [
        (0, 0, 1),
        (1, 1, 1),
        (960, 500, 1),
        (961, 500, 2),
        (4800, 500, 5),
        (4800, 3, 3),
        (36000, 10**4, 10),
        (36001, 10**4, 11),
        (10**6, 10**4, 48),
    ],
)
def test_shard_count_fills_each_shard_to_its_target_within_the_limit_unless_the_budget_needs_more(
    seconds: float, mutants: int, expected: int
) -> None:
    assert plan.shard_count(seconds, mutants, 240, 10) == expected


@pytest.mark.parametrize(("quota", "workers"), [("3", 3), ("4", 4)])
def test_shards_are_sized_by_the_workers_the_batch_runner_quota_starts(tmp_path, monkeypatch, quota, workers):
    from scripts.ci_mutation.measured import plan_shards

    monkeypatch.setenv("MUTATION_SHARD_CPU_QUOTA", quota)
    assert plan.shard_count(workers * 240 * 4, 500, 240, 10) == 4
    tests = _timed_tests(tmp_path, {name: 10 for name in "abcdefghijkl"})
    assert plan.slowest_bucket(tmp_path, tests, 1) == pytest.approx(120 / workers, abs=0.1)
    assert plan_shards({"scripts.sample.x__mutmut_1": 1.0})["workers"] == workers


def test_every_mutation_planning_step_reads_the_batch_runner_cpu_quota():
    import yaml

    planners = (
        "scripts.ci_mutation.plan ",
        "scripts.ci_mutation.measured ",
        "scripts.ci_mutation.probed ",
        "scripts.ci_mutation.replay prepare",
    )
    steps = {
        f"{path.name}/{name}/{index}": step
        for path in sorted((Path(__file__).parents[1] / ".github/workflows").glob("*.yml"))
        for name, job in (yaml.safe_load(path.read_text())["jobs"] or {}).items()
        for index, step in enumerate(job.get("steps", []))
        if any(planner in step.get("run", "") for planner in planners)
    }
    assert len(steps) >= 4
    assert [key for key, step in steps.items() if step.get("env", {}).get("MUTATION_SHARD_CPU_QUOTA") != "3"] == []


def _timed_tests(tmp_path, seconds, marks=None):
    (tmp_path / "tests").mkdir(exist_ok=True)
    for name in seconds:
        mark = (
            f'import pytest\n\npytestmark = pytest.mark.xdist_group("{marks[name]}")\n' if name in (marks or {}) else ""
        )
        (tmp_path / f"tests/test_{name}.py").write_text(mark + "def test_x():\n    pass\n")
    (tmp_path / ".test_durations").write_text(
        json.dumps({f"tests/test_{name}.py::test_x": value for name, value in seconds.items()})
    )
    return [f"tests/test_{name}.py" for name in sorted(seconds)]


@pytest.mark.parametrize(
    ("target", "limit", "expected"),
    [(81, 10, (1, 80)), (41, 10, (2, 40)), (21, 10, (4, 20)), (5, 10, (4, 20)), (5, 3, (2, 40))],
)
def test_stats_parts_stop_at_the_target_or_where_one_file_sets_the_floor(tmp_path, target, limit, expected):
    tests = _timed_tests(tmp_path, {name: 20 for name in "abcdefghijklmnop"})
    parts, wall = plan.stats_part_count(tmp_path, tests, target, limit)
    assert (parts, wall) == (expected[0], pytest.approx(expected[1], abs=0.1))


@pytest.mark.feature("mutation-stats-parts-fit-their-budget")
def test_stats_parts_pass_the_limit_only_until_a_bucket_fits_the_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MUTATION_SHARD_CPU_QUOTA", "1")
    tests = _timed_tests(tmp_path, {f"n{index:03}": 60 for index in range(132)})
    before, fitting, after = (plan.slowest_bucket(tmp_path, tests, parts) for parts in (10, 11, 12))
    assert before > fitting > after
    monkeypatch.setattr(plan, "STATS_BUCKET_SECONDS", fitting)
    file_seconds = plan.file_seconds
    asked: list[tuple[Any, ...]] = []

    def once(*args: Any, **kwargs: Any) -> dict[str, float]:
        asked.append(args)
        return file_seconds(*args, **kwargs)

    monkeypatch.setattr(plan, "file_seconds", once)
    assert plan.stats_part_count(tmp_path, tests, 60, 10) == (11, fitting)
    assert len(asked) == 1


@pytest.mark.feature("mutation-stats-parts-fit-their-budget")
def test_stats_parts_stop_at_two_waves_of_runners(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MUTATION_SHARD_CPU_QUOTA", "1")
    tests = _timed_tests(tmp_path, {f"n{index:03}": 300 for index in range(600)})
    assert plan.MAX_STATS_PARTS == 24
    assert plan.stats_part_count(tmp_path, tests, 60, 10) == (24, plan.slowest_bucket(tmp_path, tests, 24))


@pytest.mark.feature("mutation-stats-parts-fit-their-budget")
def test_a_test_without_a_stored_time_weighs_as_much_as_the_mean_of_the_timed_ones(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MUTATION_SHARD_CPU_QUOTA", "3")
    names = [f"n{index:03}" for index in range(60)]
    tests = _timed_tests(tmp_path, dict.fromkeys(names, 64))
    known = plan.stats_part_count(tmp_path, tests, 60, 10)
    timed = {f"tests/test_{name}.py::test_x": 64 for name in names[::2]}
    (tmp_path / ".test_durations").write_text(json.dumps(timed))
    parts, wall = plan.stats_part_count(tmp_path, tests, 60, 10)
    assert (parts, wall) == (known[0], pytest.approx(known[1], abs=0.1))


@pytest.mark.feature("mutation-stats-parts-fit-their-budget")
@pytest.mark.parametrize(
    ("bucket", "measured"),
    [
        (57, 136),
        (60, 145),
        (60, 148),
        (64, 97),
        (79, 197),
        (103, 203),
        (108, 276),
        (113, 164),
        (114, 181),
        (127, 234),
        (129, 238),
        (132, 256),
        (182, 306),
        (224, 426),
        (224, 435),
        (229, 437),
        (378, 998),
    ],
)
def test_a_measured_statistics_part_stays_within_twice_its_estimate(bucket: float, measured: float) -> None:
    assert measured / 2 <= plan.stats_part_seconds(bucket) <= measured * 2


@pytest.mark.feature("mutation-stats-parts-fit-their-budget")
def test_a_plan_without_a_statistics_test_expects_no_part_time() -> None:
    assert plan.stats_part_seconds(0) == 0


@pytest.mark.feature("mutation-stats-count-fixed-job-time")
@pytest.mark.parametrize(
    ("files", "each", "expected"),
    [(30, 64, (5, 128)), (90, 30, (6, 150)), (30, 100, (10, 100))],
    ids=["measured-ten-jobs-of-64-seconds", "stops-under-the-bucket-bound", "keeps-the-count-past-the-bound"],
)
def test_stats_parts_count_the_fixed_time_of_a_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, files: int, each: int, expected: tuple[int, int]
) -> None:
    monkeypatch.setenv("MUTATION_SHARD_CPU_QUOTA", "3")
    tests = _timed_tests(tmp_path, {f"n{index:03}": each for index in range(files)})
    parts, wall = plan.stats_part_count(tmp_path, tests, 60, 10)
    assert (parts, wall) == (expected[0], pytest.approx(expected[1], abs=0.1))
    split = plan.partition(tests, plan.file_seconds(tmp_path, tests), parts)
    assert sorted(test for chosen in split for test in chosen) == tests


@pytest.mark.feature("mutation-stats-count-fixed-job-time")
@pytest.mark.parametrize(
    ("five", "more", "expected"),
    [(126, 100, 5), (133, 100, 6), (160, 150, 5), (161, 150, 10)],
    ids=["a-sixth-job-costs-more", "a-sixth-job-saves-more", "at-the-bucket-bound", "above-the-bucket-bound"],
)
def test_stats_parts_weigh_waiting_and_runner_seconds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, five: int, more: int, expected: int
) -> None:
    walls = [400, 400, 400, 400, five, more, more, more, more, 59]
    monkeypatch.setattr(plan, "slowest_bucket", lambda root, tests, parts, seconds: walls[parts - 1])
    tests = _timed_tests(tmp_path, {"a": 1})
    assert plan.stats_part_count(tmp_path, tests, 60, 10) == (expected, walls[expected - 1])


@pytest.mark.feature("mutation-stats-count-fixed-job-time")
def test_the_live_check_fails_once_the_fixed_time_is_not_counted(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks import stats_job_count
    from scripts.swarm import fresh_proof

    assert fresh_proof.CHECKS["stats-jobs-count-fixed-time"] is stats_job_count.counted
    assert stats_job_count.counted()
    monkeypatch.setattr(plan, "STATS_JOB_FIXED_SECONDS", 0.0)
    assert not stats_job_count.counted()


@pytest.mark.feature("mutation-stats-count-fixed-job-time")
def test_the_planner_knows_how_many_stats_parts_share_the_plan_job() -> None:
    workflow = yaml.safe_load(Path(".github/workflows/proofs.yml").read_text())
    collect = next(step for step in workflow["jobs"]["mutation-plan"]["steps"] if step.get("id") == "collect")
    assert f'(( $(jq length <<< "$PARTS") <= {plan.SHARED_STATS_PARTS} ))' in collect["run"]


@pytest.mark.feature("mutation-stats-parts-fit-their-budget")
@pytest.mark.parametrize(
    ("wall", "fewest", "expected"),
    [(703, 3, 5), (240, 1, 1), (241, 1, 5), (80, 3, 3), (81, 3, 5)],
    ids=["run-52254501532", "one-at-the-bound", "one-over-it", "three-at-the-bound", "three-over-it"],
)
def test_stats_parts_share_the_plan_job_only_while_its_runner_holds_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wall: int, fewest: int, expected: int
) -> None:
    walls = [wall * 2] * (fewest - 1) + [wall] * (25 - fewest)
    monkeypatch.setattr(plan, "slowest_bucket", lambda root, tests, parts, seconds: walls[parts - 1])
    tests = _timed_tests(tmp_path, {"a": 1})
    assert plan.stats_part_count(tmp_path, tests, 60, 10) == (expected, wall)


@pytest.mark.feature("mutation-stats-parts-fit-their-budget")
@pytest.mark.parametrize(("parts", "load"), [(1, 70), (3, 210), (4, 280), (5, 70), (24, 70)])
def test_parts_on_the_runner_of_the_plan_job_add_their_buckets(parts: int, load: int) -> None:
    assert plan.runner_bucket(parts, 70) == load


def test_stats_parts_split_a_shared_group_across_parts_but_never_inside_one(tmp_path):
    tests = _timed_tests(tmp_path, {name: 10 for name in "abcdefgh"}, dict.fromkeys("abcdefgh", "port"))
    assert plan.slowest_bucket(tmp_path, tests, 1) == pytest.approx(80, abs=0.1)
    assert plan.stats_part_count(tmp_path, tests, 21, 10) == (4, pytest.approx(20, abs=0.1))
    assert plan.stats_part_count(tmp_path, [], 20, 10) == (1, 0)


def test_stats_parts_read_the_stored_durations_once(tmp_path, monkeypatch):
    tests = _timed_tests(tmp_path, {name: 20 for name in "abcdefgh"})
    reads = []
    read_text = Path.read_text

    def counted(self, *args, **kwargs):
        if self.name == ".test_durations":
            reads.append(self)
        return read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", counted)
    assert plan.stats_part_count(tmp_path, tests, 21, 10) == (2, pytest.approx(20, abs=0.1))
    assert len(reads) == 1


@pytest.mark.parametrize(("target", "limit", "expected"), [(81, 10, (2, 80)), (41, 10, (4, 40)), (5, 3, (2, 80))])
def test_statistics_parts_balance_recorded_cases_within_one_file(tmp_path, target, limit, expected):
    (tmp_path / "tests").mkdir()
    test = "tests/test_sample.py"
    (tmp_path / test).write_text("def test_value(): pass\n")
    (tmp_path / ".test_durations").write_text(
        json.dumps({f"{test}::test_value[{value}]@shared": 40 for value in range(4)})
    )
    parts, wall = plan.stats_part_count(tmp_path, [test], target, limit)
    assert (parts, wall) == (expected[0], pytest.approx(expected[1], abs=0.1))


def test_statistics_parts_use_traced_timings_when_units_underestimate_collection(tmp_path, monkeypatch):
    (tmp_path / "tests").mkdir()
    test = "tests/test_sample.py"
    (tmp_path / test).write_text("def test_value(): pass\n")
    nodes = [f"{test}::test_value[{value}]" for value in range(4)]
    (tmp_path / ".test_durations").write_text(json.dumps(dict.fromkeys(nodes, 1)))
    cache = tmp_path / ".mutation-stats-cache"
    cache.mkdir()
    monkeypatch.setenv("MUTATION_STATS_CACHE", str(cache))
    (cache / "successful.json").write_text(json.dumps({"status": 0, "durations": dict.fromkeys(nodes, 40)}))
    (cache / "failed.json").write_text(json.dumps({"status": 1, "durations": dict.fromkeys(nodes, 1000)}))
    assert plan.stats_part_count(tmp_path, [test], 41, 10) == (4, pytest.approx(40, abs=0.1))


def _project(tmp_path, durations):
    (tmp_path / "scripts").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "pyproject.toml").write_text('[tool.mutmut]\nsource_paths = ["scripts/"]\n')
    (tmp_path / "scripts/sample.py").write_text(
        "def f(a, b):\n    return a - b\n\n\ndef g(a):\n    return a > 1\n\n\nLIMIT = 5\n"
    )
    (tmp_path / "scripts/other.py").write_text("def h(a):\n    return a * 3\n")
    (tmp_path / "scripts/plain.py").write_text("VALUE = 1\n")
    (tmp_path / "tests/test_sample.py").write_text("from scripts.sample import f\n")
    (tmp_path / "tests/test_other.py").write_text("from scripts.other import h\n")
    (tmp_path / ".test_durations").write_text(json.dumps(durations))


def test_estimate_counts_each_changed_line_mutant_and_its_selected_tests(tmp_path, monkeypatch):
    from scripts.ci_mutation.selection import changed_mutations

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("mutmut.configuration._config", None)
    timings = {"tests/test_sample.py::t1": 0.2, "tests/test_sample.py::Case::t2": 0.6, "tests/test_x.py::t": 9}
    _project(tmp_path, timings | {"tests/test_other.py::t": 2.0})
    source = (tmp_path / "scripts/sample.py").read_text()
    per_mutant = plan.MUTANT_SECONDS
    for lines in ({2}, {2, 6}):
        _, mutations = changed_mutations("scripts/sample.py", source, lines)
        seconds, mutants, tests = plan.estimate(tmp_path, {"scripts/sample.py": lines})
        assert mutants == len(mutations) > 0
        assert seconds == pytest.approx(mutants * per_mutant)
        assert tests == ["tests/test_sample.py"]
    sample = plan.estimate(tmp_path, {"scripts/sample.py": {2}})
    other = plan.estimate(tmp_path, {"scripts/other.py": {2}})
    both = plan.estimate(tmp_path, {"scripts/plain.py": {1}, "scripts/sample.py": {2}, "scripts/other.py": {2}})
    assert other[1] > 0
    assert both == (
        pytest.approx(sample[0] + other[0]),
        sample[1] + other[1],
        ["tests/test_other.py", "tests/test_sample.py"],
    )
    assert plan.estimate(tmp_path, {"scripts/sample.py": {3}}) == (0, 0, ["tests/test_sample.py"])
    assert changed_mutations("scripts/sample.py", source, {9})[1]
    assert plan.estimate(tmp_path, {"scripts/sample.py": {9}}) == (0, 0, ["tests/test_sample.py"])
    assert plan.estimate(tmp_path, {"scripts/plain.py": {1}}) == (0, 0, [])


def test_estimate_names_the_file_whose_pragma_is_broken(tmp_path, monkeypatch):
    from mutmut.mutation.pragma_handling import PragmaParseError

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("mutmut.configuration._config", None)
    _project(tmp_path, {})
    (tmp_path / "scripts/broken.py").write_text("# pragma: no mutate end\ndef f():\n    return 1\n")
    (tmp_path / "tests/test_broken.py").write_text("from scripts.broken import f\n")
    with pytest.raises(PragmaParseError, match="at scripts/broken.py:1"):
        plan.estimate(tmp_path, {"scripts/broken.py": {3}})


@pytest.mark.parametrize("decorator, refused", [("@opaque\n", True), ("@dataclasses.dataclass\n", False)])
def test_estimate_refuses_changed_function_lines_that_produce_no_mutant(tmp_path, monkeypatch, decorator, refused):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("mutmut.configuration._config", None)
    _project(tmp_path, {})
    source = f"import dataclasses\n\n{decorator}class Box:\n    def doubled(self, value):\n        return value * 2\n"
    (tmp_path / "scripts/cached.py").write_text(source)
    (tmp_path / "tests/test_cached.py").write_text("from scripts.cached import Box\n")
    line = source.splitlines().index("        return value * 2") + 1
    if refused:
        with pytest.raises(SystemExit) as refusal:
            plan.estimate(tmp_path, {"scripts/cached.py": {line}})
        assert str(refusal.value) == "scripts/cached.py: not mutated, changed functions produce no mutants: doubled"
    else:
        assert plan.estimate(tmp_path, {"scripts/cached.py": {line}})[1] == 2
    assert plan.estimate(tmp_path, {"scripts/cached.py": {1}})[1] == 0


@pytest.mark.parametrize("decorator", ["@functools.lru_cache(maxsize=1)", "@functools.cache"])
def test_estimate_plans_cached_function_body_mutants(tmp_path, monkeypatch, decorator):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("mutmut.configuration._config", None)
    _project(tmp_path, {})
    source = f"import functools\n\n{decorator}\ndef doubled(value):\n    return value * 2\n"
    (tmp_path / "scripts/cached.py").write_text(source)
    (tmp_path / "tests/test_cached.py").write_text("from scripts.cached import doubled\n")
    assert plan.estimate(tmp_path, {"scripts/cached.py": {5}})[1:] == (2, ["tests/test_cached.py"])


@pytest.mark.parametrize("decorator, refused", [("@opaque\nclass Box:\n    ", True), ("", False)])
def test_estimate_refuses_an_ungraded_changed_function_beside_a_graded_one(tmp_path, monkeypatch, decorator, refused):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("mutmut.configuration._config", None)
    _project(tmp_path, {})
    source = f"import functools\n\n\ndef tripled(value):\n    return value * 3\n\n\n{decorator}def doubled(value):\n{'    ' if refused else ''}    return value * 2\n"
    (tmp_path / "scripts/mixed.py").write_text(source)
    (tmp_path / "tests/test_mixed.py").write_text("from scripts.mixed import doubled, tripled\n")
    lines = {5, next(index for index, line in enumerate(source.splitlines(), 1) if line.strip() == "return value * 2")}
    if refused:
        with pytest.raises(SystemExit) as refusal:
            plan.estimate(tmp_path, {"scripts/mixed.py": lines})
        assert str(refusal.value) == "scripts/mixed.py: not mutated, changed functions produce no mutants: doubled"
    else:
        assert plan.estimate(tmp_path, {"scripts/mixed.py": lines})[1] == 4


def test_estimate_names_each_ungraded_function_in_source_order(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("mutmut.configuration._config", None)
    _project(tmp_path, {})
    source = "\n\n@opaque\nclass Box:\n    def tripled(value):\n        return value * 3\n\n\n    def doubled(value):\n        return value * 2\n"
    (tmp_path / "scripts/mixed.py").write_text(source)
    (tmp_path / "tests/test_mixed.py").write_text("from scripts.mixed import doubled, tripled\n")
    with pytest.raises(SystemExit) as refusal:
        plan.estimate(tmp_path, {"scripts/mixed.py": {6, 10}})
    assert str(refusal.value) == "scripts/mixed.py: not mutated, changed functions produce no mutants: tripled, doubled"


def _budget_project(tmp_path, monkeypatch, seconds, timed):
    _project(tmp_path, {})
    tests = _timed_tests(tmp_path, timed)
    source = "".join(f"def f{index}():\n    return {index}\n\n" for index in range(40))
    (tmp_path / "scripts/budget.py").write_text(source)
    for path in tests:
        with (tmp_path / path).open("a") as stream:
            stream.write("from scripts.budget import f0\n")
    lines = set(range(1, len(source.splitlines()) + 1))
    monkeypatch.setattr(plan, "MUTANT_SECONDS", seconds / 40)
    return {"scripts/budget.py": lines} if seconds else {}, tests


def test_main_writes_one_matrix_entry_per_shard(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("mutmut.configuration._config", None)
    changes, tests = _budget_project(tmp_path, monkeypatch, 1601.4, {f"t{n}": 120.6 for n in range(9)})
    output = tmp_path / "github-output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setattr(
        "sys.argv", ["plan", "--base", "base", "--target", "100", "--limit", "4", "--stats-target", "100"]
    )
    calls = []

    def bases(root, base, head, *args):
        calls.append((root, base, head))
        return ["earlier", "merged"]

    def discover(root, bases, head):
        calls.append((root, bases, head))
        return changes

    monkeypatch.setattr(plan, "own_bases", bases)
    monkeypatch.setattr(plan, "discover_changes", discover)
    assert plan.main() == 0
    assert calls == [(tmp_path, "base", "HEAD"), (tmp_path, ["earlier", "merged"], "HEAD")]
    assert json.loads((tmp_path / ".mutation-selection.json").read_text()) == {"scripts/budget.py": tests}
    assert (tmp_path / ".mutation-plan.json").read_text() == '{"shards": 4, "stats_parts": 3}\n'
    assert output.read_text() == (
        "shards=[0, 1, 2, 3]\nstats_parts=[0, 1, 2]\nbases=earlier,merged\nchanged=1\nbrowser=false\ndocker=false\n"
    )
    text = capsys.readouterr().out
    assert re.sub(r": \d+\.\d$", "", text, flags=re.MULTILINE).startswith(
        "Mutation bases: earlier merged\n"
        "Mutation plan seconds, changes and recorded coverage\n"
        "Mutation plan seconds, test selection and mutant counts\n"
        "Mutation plan seconds, first tests\n"
        "Mutation plan seconds, test checks and statistics parts\n"
        "Changed line mutants: 40\n"
    )
    assert "Estimated mutation seconds: 1601, slowest stats bucket: 121\n" in text
    assert "Estimated seconds of a statistics part: 660\n" in text
    assert "Mutation shards: 4\nStats parts: 3\n" in text
    assert re.search(r"^Mutation plan CPU seconds: \d+\.\d$", text, re.MULTILINE)
    assert plan.scope.HELD == {}


@pytest.mark.parametrize("changed", [{}, {"scripts/sample.py": {2}}])
def test_main_reads_the_recorded_coverage_only_when_a_module_changed(tmp_path, monkeypatch, capsys, changed):
    _project(tmp_path, {})
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.argv", ["plan", "--base", "base", "--repository", "owner/repo"])
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "github-output"))
    calls = []

    def discover(root, bases, head):
        calls.append(("discover", root, bases, head))
        return changed

    started = threading.Event()

    def record(repository):
        started.set()
        return None, ""

    def bases(*args):
        # The record read is already running while the bases are worked out.
        assert not changed or started.wait(10)
        return ["base"]

    monkeypatch.setattr(plan, "read_record", record)
    monkeypatch.setattr(plan, "touches_code", lambda *args: calls.append(("touches", *args)) or bool(changed))
    monkeypatch.setattr(plan, "own_bases", bases)
    monkeypatch.setattr(plan, "discover_changes", discover)
    assert plan.main() == 0
    assert calls == [("touches", tmp_path, "base", "HEAD"), ("discover", tmp_path, ["base"], "HEAD")]
    assert started.is_set() is bool(changed)
    assert f"changed={len(changed)}\n" in (tmp_path / "github-output").read_text()
    if not changed:
        assert "No change remains to mutate, so the recorded dev coverage is not read.\n" in capsys.readouterr().out


@pytest.mark.parametrize(
    "changed, touched",
    [
        ("scripts/sample.py", True),
        ("hooks/sample.py", True),
        ("scripts/caf\u00e9.py", True),
        ("scripts/notes.txt", False),
        ("tests/test_x.py", False),
    ],
)
def test_touches_code_names_only_hooks_or_scripts_python_changes(tmp_path, changed, touched):
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "commit", "-q", "--allow-empty", "-m", "base")
    _git(tmp_path, "branch", "base")
    (tmp_path / changed).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / changed).write_text("VALUE = 1\n")
    _git(tmp_path, "add", changed)
    _git(tmp_path, "commit", "-qm", "change")
    assert plan.touches_code(tmp_path, "base", "HEAD") is touched


@pytest.mark.parametrize(("changed", "touched"), [("tests/shards.py", True), ("tests/unrun.py", False)])
@pytest.mark.feature("mutation-and-semgrep-cover-ci-test-helpers")
def test_touches_code_names_a_ci_helper_a_workflow_runs(tmp_path: Path, changed: str, touched: bool) -> None:
    _git(tmp_path, "init", "-q")
    (tmp_path / ".github" / "workflows").mkdir(parents=True)
    (tmp_path / ".github" / "workflows" / "ci.yml").write_text("run: python -m tests.shards\n")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "shards.py").write_text("VALUE = 0\n")
    _git(tmp_path, "add", "--all")
    _git(tmp_path, "commit", "-qm", "base")
    _git(tmp_path, "branch", "base")
    (tmp_path / changed).write_text("VALUE = 1\n")
    _git(tmp_path, "add", changed)
    _git(tmp_path, "commit", "-qm", "change")
    assert plan.touches_code(tmp_path, "base", "HEAD") is touched


@pytest.mark.parametrize("source, matched", [("sample", False), ("sample", True), ("plain", False)])
def test_planning_refuses_an_unmatched_module_before_publishing_statistics(tmp_path, monkeypatch, source, matched):
    _project(tmp_path, {})
    (tmp_path / "tests/test_sample.py").unlink()
    if matched:
        (tmp_path / "tests/test_sample.py").write_text("from scripts.sample import f\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.argv", ["plan"])
    monkeypatch.setattr(plan, "own_bases", lambda *args: ["base"])
    monkeypatch.setattr(plan, "discover_changes", lambda *args: {f"scripts/{source}.py": {2}})
    output = tmp_path / "github-output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    if source == "sample" and not matched:
        with pytest.raises(SystemExit) as refusal:
            plan.main()
        assert str(refusal.value) == "scripts/sample.py: not mutated, no matching or importing test modules"
        assert not output.exists()
        assert not (tmp_path / ".mutation-selection.json").exists()
    else:
        assert plan.main() == 0
        assert "stats_parts=" in output.read_text()


@pytest.mark.parametrize(
    "imports, grouped, refused",
    [
        ("import mcp\n", False, True),
        ("import mcp\n", True, True),
        ("def test_sdk():\n    import mcp\n", False, True),
        ("def test_sdk():\n    import mcp\n", True, False),
    ],
)
def test_planning_checks_selected_test_collection_and_worker_contracts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, imports: str, grouped: bool, refused: bool
) -> None:
    _project(tmp_path, {})
    group = 'pytestmark = pytest.mark.xdist_group("mcp-sdk")\n' if grouped else ""
    (tmp_path / "tests/test_sample.py").write_text("from scripts.sample import f\n" + group + imports)
    (tmp_path / "tests/test_unrelated.py").write_text("import mcp\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.argv", ["plan"])
    monkeypatch.setattr(plan, "own_bases", lambda *args: ["base"])
    monkeypatch.setattr(plan, "discover_changes", lambda *args: {"scripts/sample.py": {2}})
    output = tmp_path / "github-output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    if refused:
        with pytest.raises(SystemExit, match="tests/test_sample.py"):
            plan.main()
        assert not output.exists()
        assert not (tmp_path / ".mutation-selection.json").exists()
    else:
        assert plan.main() == 0
        assert "stats_parts=" in output.read_text()


def test_a_grouped_sdk_walk_leaves_no_module_marked_clean_for_a_later_test(tmp_path: Path) -> None:
    (tmp_path / "scripts").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "scripts/lazy.py").write_text("def load():\n    import mcp\n")
    group = 'pytestmark = pytest.mark.xdist_group("mcp-sdk")\n'
    (tmp_path / "tests/test_a.py").write_text("from scripts.lazy import load\n" + group)
    (tmp_path / "tests/test_b.py").write_text("from scripts.lazy import load\n")
    plan.validate_tests(tmp_path, ["tests/test_a.py::test_one"])
    with pytest.raises(SystemExit, match="tests/test_b.py: loads the MCP SDK without the mcp-sdk worker group"):
        plan.validate_tests(tmp_path, ["tests/test_a.py::test_one", "tests/test_b.py::test_two"])


def test_a_module_a_clean_run_walk_visited_is_not_walked_again_for_a_later_test(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import collection_imports

    (tmp_path / "scripts").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "scripts/leaf.py").write_text("")
    (tmp_path / "scripts/clean.py").write_text("def run():\n    import scripts.leaf\n")
    (tmp_path / "tests/test_a.py").write_text("from scripts.clean import run\n")
    (tmp_path / "tests/test_b.py").write_text("from scripts.clean import run\n")
    walks = []
    loads_heavy = collection_imports.loads_heavy

    def counted(root: Path, name: str, seen: set[str]) -> bool:
        if name not in seen:
            walks.append(name)
        return loads_heavy(root, name, seen)

    monkeypatch.setattr(collection_imports, "loads_heavy", counted)
    monkeypatch.setattr(plan, "loads_heavy", counted)
    plan.validate_tests(tmp_path, ["tests/test_a.py::test_one", "tests/test_b.py::test_two"])
    assert walks.count("scripts.leaf") == 1


def test_planning_follows_selected_test_package_imports(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _project(tmp_path, {})
    (tmp_path / "tests/__init__.py").write_text("import mcp\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.argv", ["plan"])
    monkeypatch.setattr(plan, "own_bases", lambda *args: ["base"])
    monkeypatch.setattr(plan, "discover_changes", lambda *args: {"scripts/sample.py": {2}})
    with pytest.raises(SystemExit, match="tests/test_sample.py"):
        plan.main()


@pytest.mark.parametrize(
    ("seconds", "timed", "shards", "parts"),
    [
        (0, {}, "[0]", "[0]"),
        (962, dict.fromkeys("abcde", 15.24), "[0, 1, 2]", "[0]"),
        (480, {"a": 1}, "[0]", "[0]"),
        (481, {"a": 1}, "[0, 1]", "[0]"),
        (10**6, {f"t{n}": 30 for n in range(40)}, json.dumps(list(range(40))), json.dumps(list(range(5)))),
    ],
)
def test_main_defaults_to_origin_dev_a_two_minute_target_a_one_minute_stats_bucket_and_the_shard_budget(
    tmp_path, monkeypatch, seconds, timed, shards, parts
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("mutmut.configuration._config", None)
    changes, tests = _budget_project(tmp_path, monkeypatch, seconds, timed)
    output = tmp_path / "github-output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setattr("sys.argv", ["plan"])
    calls = []

    def bases(root, base, head, *args):
        calls.append((root, base, head))
        return ["base"]

    monkeypatch.setattr(plan, "own_bases", bases)
    monkeypatch.setattr(plan, "discover_changes", lambda *args: changes)
    assert plan.main() == 0
    assert calls == [(tmp_path, "origin/dev", "HEAD")]
    assert json.loads((tmp_path / ".mutation-selection.json").read_text()) == (
        {"scripts/budget.py": tests} if seconds else {}
    )
    assert output.read_text() == (
        f"shards={shards}\nstats_parts={parts}\nbases=base\nchanged={int(bool(seconds))}\nbrowser=false\ndocker=false\n"
    )


@pytest.mark.parametrize(
    ("ceiling", "shards", "run_id", "expected"),
    [
        (1, 1, 1000, (1, 0)),
        (30, 3, 1000, (10, 0)),
        (30, 5, 1001, (6, 5)),
        (10, 3, 1002, (3, 0)),
        (31, 3, 1009, (10, 9)),
        (2, 3, 1000, (1, 0)),
    ],
)
def test_mutation_lanes_follow_batch_capacity_and_actual_stage_width(ceiling, shards, run_id, expected):
    from scripts.ci_mutation.lanes import allocation

    assert allocation(ceiling, shards, run_id) == expected


@pytest.mark.parametrize(("ceiling", "shards"), [(0, 3), (-1, 3), (30, 0), (30, -1)])
def test_mutation_lanes_reject_missing_capacity_or_stage_width(ceiling, shards):
    from scripts.ci_mutation.lanes import allocation

    with pytest.raises(ValueError, match="^Batch ceiling and stage width must be positive$"):
        allocation(ceiling, shards, 1000)


def test_mutation_lanes_read_the_authoritative_public_batch_ceiling(tmp_path, monkeypatch, capsys):
    from scripts.ci_mutation.lanes import main

    values = tmp_path / "values.yaml"
    values.write_text("gha-runner-scale-set:\n  maxRunners: 30\n")
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setattr("sys.argv", ["lanes", "--values", str(values), "--shards", "[0, 1, 2]", "--run-id", "1009"])
    assert main() == 0
    assert output.read_text() == "ceiling=30\nlanes=10\nlane=9\n"
    assert capsys.readouterr().out == "ceiling=30\nlanes=10\nlane=9\n"


def test_mutation_lanes_reuse_the_same_ceiling_after_refining_shards(tmp_path, monkeypatch):
    from scripts.ci_mutation.lanes import main

    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setattr("sys.argv", ["lanes", "--ceiling", "30", "--shards", "[0, 1, 2, 3, 4]", "--run-id", "1009"])
    assert main() == 0
    assert output.read_text() == "ceiling=30\nlanes=6\nlane=1\n"


@pytest.mark.parametrize("missing", ["--ceiling", "--shards", "--run-id"])
def test_mutation_lane_cli_requires_capacity_width_and_run(missing, monkeypatch):
    from scripts.ci_mutation.lanes import main

    arguments = {"--ceiling": "30", "--shards": "[0, 1, 2]", "--run-id": "1009"}
    monkeypatch.setattr(
        "sys.argv", ["lanes", *(value for pair in arguments.items() if pair[0] != missing for value in pair)]
    )
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 2


def test_the_import_scan_finds_imports_nested_in_every_statement_body():
    source = """
import a
from . import sibling
def f():
    import b
class C:
    from c import d
if x:
    import e
else:
    import f2
for i in y:
    pass
else:
    import g
while z:
    import h
try:
    import i
except E:
    import j
else:
    import k
finally:
    import l
with m:
    import n
match v:
    case 1:
        import o
async def q():
    async with r:
        import s
value = lambda: __import__("t")
"""
    names = plan._imported("scripts/pkg/mod.py", source)
    imported = {"a", "b", "e", "f2", "g", "h", "i", "j", "k", "l", "n", "o", "s"}
    assert set(names) == imported | {"scripts.pkg", "scripts.pkg.sibling", "c", "c.d"}
    assert len(names) == len(imported) + 4
    assert plan._imported("scripts/x.py", "def broken(:\n") == []


def test_narrowing_keeps_the_covering_tests_of_a_fully_recorded_file_and_whole_other_files(tmp_path):
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_recorded.py").write_text(
        "def test_a():\n    pass\nclass TestB:\n    def test_c(self):\n        pass\n"
    )
    (tests / "test_partial.py").write_text("def test_d():\n    pass\ndef test_e():\n    pass\n")
    (tests / "test_stale.py").write_text("def test_f():\n    pass\n")
    chosen = ["tests/test_partial.py", "tests/test_recorded.py", "tests/test_stale.py"]
    covering = {"tests/test_recorded.py::TestB::test_c", "tests/test_partial.py::test_d", "tests/test_other.py::test_x"}
    recorded = {
        "tests/test_recorded.py": {"test_a", "TestB::test_c"},
        "tests/test_partial.py": {"test_d"},
        "tests/test_stale.py": {"test_f"},
    }
    assert plan.narrow(tmp_path, chosen, covering, recorded, {"tests/test_stale.py"}) == [
        "tests/test_partial.py",
        "tests/test_recorded.py::TestB::test_c",
        "tests/test_stale.py",
    ]
    assert plan.narrow(tmp_path, ["tests/test_recorded.py"], set(), recorded, set()) == ["tests/test_recorded.py"]


def _outside_manifest() -> dict[str, Any]:
    tests = {
        "tests/test_a.py::test_one": {"units": [], "files": [], "outside": ["docs/a.md"]},
        "tests/test_b.py::test_two": {"units": [], "files": ["docs/b.md"]},
        "tests/test_c.py::test_three": {"units": []},
    }
    return {"commit": "recorded", "units": [], "tests": tests, "lines": {test: {} for test in tests}}


@pytest.mark.feature("selectors-read-outside-files")
def test_a_drifted_file_a_test_opened_outside_its_record_selects_that_test() -> None:
    manifest = _outside_manifest()
    assert plan.covering_tests(manifest, set(), {"docs/a.md"}) == {"tests/test_a.py::test_one"}
    assert plan.covering_tests(manifest, set(), {"docs/b.md"}) == {"tests/test_b.py::test_two"}
    assert plan.covering_tests(manifest, set(), {"docs/other.md"}) == set()


@pytest.mark.feature("selectors-read-outside-files")
def test_a_drifted_file_a_test_opened_outside_its_record_selects_that_test_by_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest = _outside_manifest()
    monkeypatch.setattr(plan, "recorded_changes", lambda *args: [])
    assert plan.line_covering_tests(tmp_path, manifest, {}, {"docs/a.md"}) == {"tests/test_a.py::test_one"}
    assert plan.line_covering_tests(tmp_path, manifest, {}, {"docs/b.md"}) == {"tests/test_b.py::test_two"}
    assert plan.line_covering_tests(tmp_path, manifest, {}, {"docs/other.md"}) == set()


def test_defined_tests_name_test_functions_and_methods_but_not_their_nested_helpers(tmp_path):
    path = tmp_path / "test_sample.py"
    path.write_text(
        "def test_one():\n    def helper():\n        pass\n"
        "class TestGroup:\n    def test_two(self):\n        pass\n    def setup(self):\n        pass\n"
    )
    assert plan.defined_tests(path) == {"test_one", "TestGroup.test_two"}
