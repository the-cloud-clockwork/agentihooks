"""The release gate keeps each file's mutants on few shards, so a lost shard costs only the files it held."""

import json
from pathlib import Path
from typing import Any

import pytest

from scripts.ci_mutation import kept, measured, merge, probed
from scripts.ci_mutation.mutant_shards import function_name, holds
from scripts.ci_mutation.plan import SHARD_BUDGET, shard_capacity
from scripts.ci_mutation.stats import SharedStats, stats_key, write_part

pytestmark = pytest.mark.unit

GATE = Path(__file__).parent / "fixtures" / "mutation_gate_plan.json"

Plan = dict[str, Any]


@pytest.fixture(autouse=True)
def three_workers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MUTATION_SHARD_CPU_QUOTA", "3")


def early_plan(costs: dict[str, float], units: dict[str, list[float]], settled: list[str], seconds: float) -> Plan:
    """Return a measured plan of the release gate whose early stage left the split mutants of units alive."""
    splits = {
        function_name(name): {"head": [], "slices": [[str(i)] for i in range(len(unit))], "costs": unit}
        for name, unit in {**dict.fromkeys(settled, [1.0, 1.0]), **units}.items()
    }
    names = {**costs, **{name: sum(unit) for name, unit in units.items()}, **dict.fromkeys(settled, 1.0)}
    results = {**dict.fromkeys(units, "survived"), **dict.fromkeys(settled, "killed")}
    return {
        "shards": 1,
        "by_file": True,
        "assignments": dict.fromkeys(names, 0),
        "costs": names,
        "splits": splits,
        "probe": {"plan": "", "seconds": seconds, "results": results},
    }


def gate_plan() -> Plan:
    """Return the measured plan of gate 51718589995, in which two lost shards left 49 of 53 files incomplete."""
    gate = json.loads(GATE.read_text())
    costs: dict[str, float] = {}
    for path, prices in gate["files"].items():
        spent = [cost for cost, count in prices for _ in range(count)]
        costs.update({f"{kept.module(path)}.x_f__mutmut_{index}": cost for index, cost in enumerate(spent)})
    return early_plan(costs, gate["survivor_units"], gate["settled"], gate["early_seconds"])


def paths(plan: Plan) -> set[str]:
    return {name.rpartition(".")[0].replace(".", "/") + ".py" for name in plan["assignments"]}


def reports(plan: Plan) -> list[dict[str, Any]]:
    """Return what every shard of the plan reports when it grades all it holds."""
    owed = kept.planned({"keys": dict.fromkeys(paths(plan), ""), "planned": {}}, plan)
    found: list[dict[str, Any]] = []
    for shard in range(plan["shards"]):
        rows: dict[str, list[dict[str, str]]] = {}
        for name, assignment in plan["assignments"].items():
            if holds(assignment, shard):
                path = name.rpartition(".")[0].replace(".", "/") + ".py"
                rows.setdefault(path, []).append({"name": name, "status": "killed"})
        graded = [{"path": path, "rows": held} for path, held in rows.items()]
        found.append({**owed, "not_mutated": [], "graded": graded})
    return found


def shards_of(plan: Plan, module: str) -> set[int]:
    """Name the shards that hold a mutant of the module."""
    held = [shards for name, shards in plan["assignments"].items() if name.rpartition(".")[0] == module]
    return {shard for shards in held for shard in (shards if isinstance(shards, list) else [shards])}


@pytest.mark.feature("mutation-gate-keeps-files-on-few-shards")
def test_a_lost_shard_leaves_only_the_few_files_it_held_incomplete() -> None:
    plan = probed.probed_plan(gate_plan(), SHARD_BUDGET)
    answered = reports(plan)
    everything = merge.whole_files(answered, missing=False).keys()
    assert everything == paths(plan) and len(everything) == 53
    for lost, report in enumerate(answered):
        rest = [other for shard, other in enumerate(answered) if shard != lost]
        incomplete = everything - merge.whole_files(rest, missing=True).keys()
        assert incomplete == {entry["path"] for entry in report["graded"]}
        assert len(incomplete) <= 7
    rest = [report for shard, report in enumerate(answered) if shard not in (22, 26)]
    assert len(everything - merge.whole_files(rest, missing=True).keys()) == 2


@pytest.mark.feature("mutation-gate-keeps-files-on-few-shards")
def test_the_shards_of_a_gate_that_keeps_files_together_stay_inside_their_limit() -> None:
    early = gate_plan()
    plan = probed.probed_plan(early, SHARD_BUDGET)
    spread = probed.probed_plan({**early, "by_file": False}, SHARD_BUDGET)
    assert plan["shards"] == spread["shards"] == json.loads(GATE.read_text())["shards"]
    assert plan["estimated_worker_seconds"] == pytest.approx(spread["estimated_worker_seconds"])
    assert sum(plan["shard_worker_seconds"]) == pytest.approx(plan["estimated_worker_seconds"])
    assert max(plan["shard_worker_seconds"]) <= shard_capacity(3, SHARD_BUDGET - early["probe"]["seconds"])
    dearest = max(cost for name, cost in early["costs"].items() if function_name(name) not in early["splits"])
    assert max(plan["shard_worker_seconds"]) <= max(spread["shard_worker_seconds"]) + dearest
    assert plan["assignments"].keys() == early["assignments"].keys()


@pytest.mark.feature("mutation-gate-keeps-files-on-few-shards")
def test_the_slices_of_one_mutant_stay_on_distinct_shards_while_other_files_stay_together() -> None:
    survivor = "scripts.a.x_f__mutmut_1"
    whole = {f"scripts.{name}.x_g__mutmut_{index}": 30.0 for name in "ab" for index in range(40)}
    plan = probed.probed_plan(early_plan(whole, {survivor: [300.0, 200.0, 100.0]}, [], 0.0), SHARD_BUDGET)
    assert len(set(plan["assignments"][survivor])) == 3
    assert plan["shards"] == 6
    assert len(shards_of(plan, "scripts.b")) <= 3
    assert max(plan["shard_worker_seconds"]) <= sum(plan["shard_worker_seconds"]) / 6 + 30


@pytest.mark.feature("mutation-gate-keeps-files-on-few-shards")
def test_a_plan_that_only_fits_its_budget_spread_out_stays_spread_out() -> None:
    whole = {f"scripts.{name}.x_g__mutmut_{index}": 130.0 for name in "abc" for index in range(80)}
    settled = [f"scripts.only.x_f__mutmut_{index}" for index in range(6)]
    early = early_plan(whole, {}, settled, 0.0)
    plan = probed.probed_plan(early, SHARD_BUDGET)
    spread = probed.probed_plan({**early, "by_file": False}, SHARD_BUDGET)
    assert plan["shard_worker_seconds"] == spread["shard_worker_seconds"] == [2600.0] * 12
    assert {name: plan["assignments"][name] for name in whole} == {name: spread["assignments"][name] for name in whole}
    assert (len(shards_of(plan, "scripts.only")), len(shards_of(spread, "scripts.only"))) == (1, 6)
    roomy = probed.probed_plan(early_plan({**whole, "scripts.a.x_h__mutmut_1": 1.0}, {}, [], 0.0), SHARD_BUDGET + 100)
    assert max(len(shards_of(roomy, f"scripts.{name}")) for name in "abc") < 12


@pytest.mark.feature("mutation-gate-keeps-files-on-few-shards")
def test_a_mutant_the_early_stage_settled_goes_to_a_shard_of_its_file() -> None:
    whole = {f"scripts.{name}.x_g__mutmut_{index}": 500.0 for name in "abc" for index in range(3)}
    settled = [f"scripts.{name}.x_f__mutmut_{index}" for name in ("b", "only") for index in range(6)]
    plan = probed.probed_plan(early_plan(whole, {}, settled, 0.0), SHARD_BUDGET)
    without = probed.probed_plan(early_plan(whole, {}, [], 0.0), SHARD_BUDGET)
    assert plan["shards"] == without["shards"] > 1
    assert shards_of(plan, "scripts.b") == shards_of(without, "scripts.b")
    assert len(shards_of(plan, "scripts.only")) == 1
    assert all(plan["costs"][name] == 0.0 for name in settled)


@pytest.mark.feature("mutation-gate-keeps-files-on-few-shards")
def test_only_a_gate_that_keeps_results_places_mutants_by_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("mutmut.configuration._config", None)
    (tmp_path / "scripts").mkdir()
    (tmp_path / "pyproject.toml").write_text('[tool.mutmut]\nsource_paths = ["scripts/"]\n')
    body = "".join(f"    value = value + {index}\n" for index in range(30))
    selected: dict[str, tuple[set[int], list[str]]] = {}
    for name in "abcd":
        (tmp_path / f"scripts/{name}.py").write_text(f"def f(value):\n{body}    return value\n")
        selected[f"scripts/{name}.py"] = (set(range(2, 33)), ["tests/test_sample.py"])
    stats = SharedStats(tmp_path / "stats", "head")
    traced = {"tests": {f"scripts.{name}.x_f": ["slow"] for name in "abcd"}, "durations": {"slow": 10.0}}
    write_part(stats.group(0).folder / "part-0.json", stats_key("head", selected), (0, 1), [traced])
    spread = measured.refine_plan(tmp_path, selected, stats)
    assert "by_file" not in spread
    assert spread["shards"] > 4
    assert all(len(shards_of(spread, f"scripts.{name}")) == spread["shards"] for name in "abcd")
    (tmp_path / kept.PLAN).write_text("{}")
    together = measured.refine_plan(tmp_path, selected, stats)
    assert together["by_file"] is True
    assert together["shards"] == spread["shards"]
    assert together["costs"] == spread["costs"]
    assert all(len(shards_of(together, f"scripts.{name}")) < spread["shards"] / 2 for name in "abcd")
