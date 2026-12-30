import argparse
import ast
import json
import math
import os
import subprocess
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mutmut.utils.format_utils import get_mutant_name

from scripts.ci_mutation import kept, lost
from scripts.ci_mutation.aside import reaching, reason, recorded
from scripts.ci_mutation.killers import KillMemory, is_direct
from scripts.ci_mutation.mutant_shards import function_name
from scripts.ci_mutation.plan import (
    BATCH_RUNNERS,
    GATE_SHARD_FILL,
    MAX_RUNNER_WAVES,
    MAX_SHARD_CEILING,
    MUTANT_SECONDS,
    SHARD_BUDGET,
    SHARD_SETUP_SECONDS,
    shard_capacity,
    shard_count,
    shard_workers,
)
from scripts.ci_mutation.scope import discover_changes, select_tests
from scripts.ci_mutation.selection import selected_mutant_names
from scripts.ci_mutation.stats import SharedStats, load_parts, lost_parts, stats_key

# Traced test seconds: every unit of a split mutant reruns the fastest tests, where most mutants die, then one slice.
HEAD_SECONDS = 20.0
SLICE_SECONDS = 120.0
PROBE_SECONDS = 120.0


def function_tests(results: list[dict]) -> tuple[dict[str, set[str]], dict[str, float], float]:
    tests, durations = {}, {}
    timed = [result for result in results if result.get("cpu") and result["durations"]]
    # A cached entry per selected path can repeat a test another overlapping path also holds.
    walls = {}
    for result in timed:
        for node, seconds in result["durations"].items():
            walls[node] = max(walls.get(node, 0.0), seconds)
    cpu = sum(result["cpu"] for result in timed)
    # Stats fork a bucket per visible CPU onto a runner whose quota is smaller, so recorded walls wait on each other.
    contention = max(1.0, sum(walls.values()) / cpu) if cpu else 1.0
    for result in results:
        for function, nodes in result["tests"].items():
            tests.setdefault(function, set()).update(nodes)
        for node, seconds in result["durations"].items():
            durations[node] = max(durations.get(node, 0.0), seconds / contention)
    return tests, durations, max([MUTANT_SECONDS, *durations.values()])


def head_seconds(seconds: list[float]) -> float:
    """Price the fastest tests that fit the head budget, or the single fastest one."""
    spent = 0.0
    for taken in sorted(seconds):
        if spent + taken <= HEAD_SECONDS:
            spent += taken
    return spent or min(seconds)


def measured_costs(
    names: list[str],
    results: list[dict],
    memory: KillMemory | None = None,
    direct: Mapping[str, Collection[str]] | None = None,
) -> dict[str, float]:
    tests, durations, missing = function_tests(results)
    functions = {function: sum(durations.get(node, missing) for node in nodes) for function, nodes in tests.items()}
    costs = {}
    for name in names:
        function = name.rpartition("__mutmut_")[0]
        # The recorded killer runs first and mutmut stops at the first failing test.
        killer = memory.killer(name) if memory is not None else None
        first = (direct or {}).get(function.rpartition(".")[0] + ".", ())
        early = [node for node in tests.get(function, ()) if is_direct(node, first)]
        seconds = (
            durations.get(killer, missing)
            if killer in tests.get(function, ())
            else head_seconds([durations.get(node, missing) for node in early])
            if early
            else functions.get(function, 0.0)
        )
        observed = memory.cost(name, tests.get(function, ())) if memory is not None else None
        costs[name] = observed if observed is not None else MUTANT_SECONDS + 1.25 * seconds
    return costs


def split_tests(
    nodes: set[str], seconds: dict[str, float], limit: int, direct: Collection[str] = ()
) -> dict[str, Any] | None:
    head: list[str] = []
    spent = 0.0
    for node in sorted(nodes, key=lambda node: (not is_direct(node, direct), seconds[node], node)):
        if spent + seconds[node] <= HEAD_SECONDS:
            head.append(node)
            spent += seconds[node]
    if nodes and not head:
        head = [min(nodes, key=lambda node: (seconds[node], node))]
        spent = seconds[head[0]]
    ordered = [node for node in nodes if node not in head]
    count = min(limit, math.ceil(sum(seconds[node] for node in ordered) / SLICE_SECONDS))
    if count < 2:
        return None
    slices, loads = [[] for _ in range(count)], [0.0] * count
    for node in sorted(ordered, key=lambda node: (-seconds[node], node)):
        index = min(range(count), key=lambda index: (loads[index], index))
        slices[index].append(node)
        loads[index] += seconds[node]
    return {
        "head": sorted(head),
        "slices": [sorted(chosen) for chosen in slices],
        "costs": [MUTANT_SECONDS + 1.25 * (spent + load) for load in loads],
        "head_seconds": spent,
    }


def measured_splits(
    names: list[str],
    results: list[dict],
    limit: int = 10,
    memory: KillMemory | None = None,
    direct: Mapping[str, Collection[str]] | None = None,
) -> dict[str, dict[str, Any]]:
    """Split long mutants; a head holding direct tests prices every unit at them, since each unit runs them first."""
    tests, durations, missing = function_tests(results)
    splits: dict[str, dict[str, Any]] = {}
    for function in sorted({function_name(name) for name in names} & tests.keys()):
        seconds = {node: durations.get(node, missing) for node in tests[function]}
        first = (direct or {}).get(function.rpartition(".")[0] + ".", ())
        split = split_tests(tests[function], seconds, limit, first)
        wanted = {node for node in split["head"] if is_direct(node, first)} if split else set()
        # Reusing the last run's slices keeps each unit's selection, so its recorded cost still matches.
        kept = memory.split(function, tests[function]) if memory is not None else None
        if kept and 2 <= len(kept["slices"]) <= limit and wanted <= set(kept["head"]):
            spent = sum(seconds[node] for node in kept["head"])
            costs = [
                MUTANT_SECONDS + 1.25 * (spent + sum(seconds[node] for node in chosen)) for chosen in kept["slices"]
            ]
            splits[function] = {**kept, "costs": costs, "head_seconds": spent}
        elif split:
            splits[function] = split
        if early := [
            seconds[node] for node in (splits[function]["head"] if function in splits else ()) if is_direct(node, first)
        ]:
            splits[function]["first"] = MUTANT_SECONDS + 1.25 * head_seconds(early)
    return splits


def assign_units(
    items: list[tuple[float, str, int | None]], units: dict[str, list[float]], count: int
) -> tuple[dict[str, int | list[int]], list[float]]:
    loads = [0.0] * count
    placed: dict[str, dict[int, int]] = {name: {} for name in units}
    whole: dict[str, int] = {}
    for cost, name, position in sorted(items, key=lambda item: (-item[0], item[1])):
        taken = placed[name].values() if position is not None else ()
        index = min((index for index in range(count) if index not in taken), key=lambda index: (loads[index], index))
        if position is None:
            whole[name] = index
        else:
            placed[name][position] = index
        loads[index] += cost
    split = {name: [shards[position] for position in range(len(units[name]))] for name, shards in placed.items()}
    return {**split, **whole}, loads


def stage_wall(count: int, loads: list[float]) -> float:
    """Price a shard stage as its waves on the batch runner pool, each paying a job's setup and its slowest shard."""
    return math.ceil(count / BATCH_RUNNERS) * (SHARD_SETUP_SECONDS + max(loads) / shard_workers())


def quickest_count(
    items: list[tuple[float, str, int | None]],
    units: dict[str, list[float]],
    counts: range,
    capacity: float,
    wall: float,
) -> int:
    """Return the fewest shards whose stage fits the wall, else the budget fitting count with the lowest stage wall."""
    walls: dict[int, float] = {}
    for count in counts:
        loads = assign_units(items, units, count)[1]
        if max(loads) > capacity:
            continue
        walls[count] = stage_wall(count, loads)
        if walls[count] <= wall:
            return count
    return min(walls, key=lambda count: (walls[count], count), default=counts[-1])


def plan_shards(
    costs: dict[str, float],
    target: float = 240,
    limit: int = 10,
    splits: dict[str, Any] | None = None,
    unit_costs: dict[str, list[float]] | None = None,
    budget: float = 1080,
    wall: float | None = None,
) -> dict[str, Any]:
    splits = splits or {}
    units: dict[str, list[float]] = {
        name: (unit_costs or {}).get(name, splits[function]["costs"])
        for name in costs
        if (function := function_name(name)) in splits
    }
    costs = {name: sum(units[name]) if name in units else cost for name, cost in costs.items()}
    items: list[tuple[float, str, int | None]] = [
        (cost, name, None) for name, cost in costs.items() if name not in units
    ]
    items += [(cost, name, position) for name, unit in units.items() for position, cost in enumerate(unit)]
    seconds = sum(costs[name] for name in sorted(costs))
    widest = max(map(len, units.values()), default=1)
    count = max(min(limit, widest), shard_count(seconds, len(items), target, limit, budget))
    ceiling = max(count, min(MAX_SHARD_CEILING, len(items)))
    capacity = shard_capacity(shard_workers(), budget)
    if wall is None:
        fits = (count for count in range(count, ceiling) if max(assign_units(items, units, count)[1]) <= capacity)
        count = next(fits, ceiling)
    else:
        count = quickest_count(items, units, range(count, ceiling + 1), capacity, wall)
    assignments, loads = assign_units(items, units, count)
    return {
        "shards": count,
        "assignments": assignments,
        "costs": costs,
        "units": "worker seconds",
        **({"unit_costs": units} if units else {}),
        "estimated_worker_seconds": seconds,
        "shard_worker_seconds": loads,
        "workers": shard_workers(),
        "splits": {function: splits[function] for function in sorted({function_name(name) for name in units})},
    }


def files_together(plan: dict[str, Any], budget: float) -> dict[str, Any]:
    """Place the whole mutants of each file on as few shards as an even share of the work leaves room on, so a lost
    shard costs few files; the plan stays as it is when that pushes a shard past the budget."""
    units: dict[str, list[float]] = plan.get("unit_costs", {})
    slices: list[tuple[float, str, int | None]] = [
        (cost, name, position) for name, unit in units.items() for position, cost in enumerate(unit)
    ]
    placed, loads = assign_units(slices, units, plan["shards"])
    files: dict[str, list[tuple[float, str]]] = {}
    for name, cost in sorted(plan["costs"].items(), key=lambda item: (-item[1], item[0])):
        if name not in units:
            files.setdefault(name.rpartition(".")[0], []).append((cost, name))
    share = plan["estimated_worker_seconds"] / plan["shards"]
    dearest = max((mutants[0][0] for mutants in files.values()), default=0.0)
    room = share + min(dearest, share / 20)
    for rest in sorted(files.values(), key=lambda mutants: (-sum(cost for cost, _ in mutants), mutants[0][1])):
        while rest:
            need = sum(cost for cost, _ in rest)
            fitting = [index for index, load in enumerate(loads) if load + need <= room]
            index = max(fitting, key=lambda index: loads[index]) if fitting else loads.index(min(loads))
            first = rest[0][1]
            left: list[tuple[float, str]] = []
            for cost, name in rest:
                if name == first or loads[index] + cost <= room:
                    placed[name] = index
                    loads[index] += cost
                else:
                    left.append((cost, name))
            rest = left
    if max(loads) > shard_capacity(plan["workers"], budget):
        return plan
    return {**plan, "assignments": placed, "shard_worker_seconds": loads}


def probe_shard_count(plan: dict[str, Any]) -> int:
    """Size the early stage so each job runs its share of split mutant heads within the early wall target."""
    heads = [
        MUTANT_SECONDS + 1.25 * plan["splits"][function]["head_seconds"]
        for name in plan["assignments"]
        if (function := function_name(name)) in plan["splits"]
    ]
    wanted = math.ceil(sum(heads) / (shard_workers() * PROBE_SECONDS))
    return max(1, min(BATCH_RUNNERS, len(heads), wanted))


def observed_unit(memory: KillMemory | None, name: str, split: dict[str, Any], tests: Collection[str]) -> float | None:
    """Return a unit's observed cost with its head, adding the head estimate to a slice a probed shard ran alone."""
    if memory is None:
        return None
    observed = memory.cost(name, {*split["head"], *tests})
    if observed is not None:
        return observed
    alone = memory.cost(name, tests)
    return None if alone is None else alone + 1.25 * split.get("head_seconds", 0.0)


def measured_plan(
    groups: list[tuple[list[str], list[dict]]],
    memory: KillMemory | None = None,
    limit: int = 10,
    direct: Mapping[str, Collection[str]] | None = None,
) -> dict[str, Any]:
    limit = min(limit, sum(len(names) for names, _ in groups))
    costs, splits, unit_costs = {}, {}, {}
    untested: set[str] = set()
    for names, results in groups:
        costs.update(measured_costs(names, results, memory, direct))
        untested.update({function_name(name) for name in names} - function_tests(results)[0].keys())
        group_splits = measured_splits(names, results, limit, memory, direct)
        splits.update(group_splits)
        for name in names:
            if (function := function_name(name)) not in group_splits:
                continue
            split = group_splits[function]
            unit_costs[name] = []
            for tests, fallback in zip(split["slices"], split["costs"], strict=True):
                observed = observed_unit(memory, name, split, tests)
                unit_costs[name].append(observed if observed is not None else split.get("first", fallback))
    plan = plan_shards(costs, limit=limit, splits=splits, unit_costs=unit_costs)
    plan["untested"] = sorted(untested)
    return {**plan, "probe_shards": probe_shard_count(plan)} if plan["splits"] else plan


@dataclass
class LeftOut:
    """The modules a plan does not grade: with their failing tests, with the lost parts that held a test of theirs, and
    the mutants of all of them."""

    failing: dict[str, list[str]] = field(default_factory=dict[str, list[str]])
    lost: dict[str, list[int]] = field(default_factory=dict[str, list[int]])
    idle: list[str] = field(default_factory=list[str])
    parts: set[int] = field(default_factory=set[int])

    def reason(self) -> str:
        """Tell why no file is left, naming every failing test and every lost part that counts."""
        failing = sorted(set[str]().union(*self.failing.values()))
        lost_ones = sorted(set[int]().union(*self.lost.values()))
        return "; ".join([reason(failing)] * bool(failing) + [lost.reason(lost_ones)] * bool(lost_ones))

    def mark(self, plan: dict[str, Any]) -> dict[str, Any]:
        """Return the plan with the mutants left out assigned to no shard, and what they are left out for."""
        for title, modules in (("A selected test fails", self.failing), ("Statistics were lost", self.lost)):
            if modules:
                print(f"::warning title=Mutation files not graded::{title}: {', '.join(sorted(modules))}")
        idle: dict[str, list[int]] = {name: [] for name in self.idle}
        told = {"failing": self.failing, "lost": self.lost, "lost_parts": sorted(self.parts)}
        return {
            **plan,
            "assignments": {**plan["assignments"], **idle},
            **{name: found for name, found in told.items() if found},
        }


def graded_names(
    root: Path,
    scope: Mapping[str, tuple[set[int], list[str]]],
    aside: list[str],
    gone: Mapping[int, list[str]],
    left: LeftOut,
) -> list[str]:
    """Return the mutants to grade, and note in left each module a test set aside or a lost part is selected for."""
    from scripts.ci_mutation.continuation import completed

    finished = completed(root)
    graded: list[str] = []
    for path, (lines, tests) in scope.items():
        generated = selected_mutant_names(path, (root / path).read_text(), lines)
        if stopped := reaching(aside, tests):
            left.failing[kept.module(path)] = stopped
        if parts := lost.reaching(gone, tests):
            left.lost[kept.module(path)] = parts
        (left.idle if stopped or parts else graded).extend(
            full for name in generated if (full := get_mutant_name(Path(path), name)) not in finished
        )
    return graded


def refine_plan(root: Path, selected: dict, stats: SharedStats) -> dict:
    measured, keys = [], []
    left = LeftOut()
    selected = {
        path: value
        for path, value in selected.items()
        if any(
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            for node in ast.walk(ast.parse((root / path).read_text()))
        )
    }
    groups = [
        [path for path in selected if path != "scripts/ci_mutation/identity.py"],
        [path for path in selected if path == "scripts/ci_mutation/identity.py"],
    ]
    for index, group in enumerate(group for group in groups if group):
        scope = {path: selected[path] for path in group}
        key = stats_key(stats.head, scope)
        keys.append(key)
        folder = stats.group(index).folder
        gone = lost_parts(folder)
        results, refusal = load_parts(folder, key, gone)
        if refusal:
            raise ValueError(refusal)
        left.parts.update(gone)
        measured.append((graded_names(root, scope, recorded(folder), gone, left), results))
    if (left.failing or left.lost) and not any(names for names, _ in measured):
        raise ValueError(f"no file is left to grade: {left.reason()}")
    planned = root / ".mutation-direct.json"
    found: dict[str, list[str]] = json.loads(planned.read_text()) if planned.is_file() else {}
    direct = {get_mutant_name(Path(path), ""): tests for path, tests in found.items()}
    plan = measured_plan(measured, KillMemory(stats.folder / "killers"), direct=direct)
    if (root / kept.PLAN).is_file():
        plan = {**files_together(plan, SHARD_BUDGET), "by_file": True}
    return {
        **left.mark(plan),
        "keys": keys,
        "head": stats.head,
    }


def untested_note(plan: dict[str, Any]) -> str:
    """Name the functions no test calls in process with the mutants and seconds they hold, or return an empty string."""
    untested: list[str] = plan.get("untested", [])
    costs: dict[str, float] = plan["costs"]
    mutants = [name for name in costs if function_name(name) in untested]
    if not mutants:
        return ""
    total: float = plan["estimated_worker_seconds"]
    return (
        f" Functions no test calls in process hold {len(mutants)} of the change's {len(costs)} mutants and"
        f" {sum(costs[name] for name in mutants):.0f} of its {total:.0f} worker seconds: {', '.join(untested)}."
    )


def budget_overrun(plan: dict[str, Any], budget: float) -> str:
    """Describe a plan whose slowest shard cannot finish at the maximum wave count, or return an empty string."""
    slowest: float = max(plan["shard_worker_seconds"])
    workers: int = plan["workers"]
    shard = shard_capacity(workers, budget)
    if slowest <= 0 or slowest <= shard:
        return ""
    units: dict[str, list[float]] = plan.get("unit_costs", {})
    largest, name = max(
        [(cost, name) for name, cost in plan["costs"].items() if name not in units]
        + [(max(costs), name) for name, costs in units.items()]
    )
    budgeted = f"against the {budget:.0f} second shard budget less {SHARD_SETUP_SECONDS:.0f} seconds of setup"
    if largest > shard:
        return (
            f"Mutant {name} alone needs {largest:.0f} worker seconds on one shard, {budgeted}, so no shard count"
            " can grade it; shorten the tests that cover it."
        ) + untested_note(plan)
    total: float = plan["estimated_worker_seconds"]
    capacity = MAX_SHARD_CEILING * shard
    return (
        f"The slowest mutation shard needs {slowest:.0f} worker seconds, {slowest / workers:.0f} seconds on"
        f" {workers} workers, {budgeted}. The change needs {total:.0f} worker seconds and {MAX_SHARD_CEILING} shards"
        f" in {MAX_RUNNER_WAVES} waves of {BATCH_RUNNERS} runners hold at most {capacity:.0f}. Never split the"
        " delivery: send it to the master."
    ) + untested_note(plan)


def too_dear(plan: dict[str, Any], budget: float) -> set[str]:
    """Name the modules a plan over budget has to do without: each with a mutant or unit no shard holds, else the
    dearest ones until the shards hold the rest. The cheapest module always stays."""
    units: dict[str, list[float]] = plan.get("unit_costs", {})
    modules: dict[str, list[float]] = {}
    for name, cost in plan["costs"].items():
        modules.setdefault(name.rpartition(".")[0], []).extend(units.get(name, [cost]))
    shard = shard_capacity(plan["workers"], budget)
    _, *dearer = sorted(modules, key=lambda module: (sum(modules[module]), module))
    if found := {module for module in dearer if max(modules[module]) > shard}:
        return found
    held = sum(map(sum, modules.values()))
    while dearer and (not found or held > GATE_SHARD_FILL * MAX_SHARD_CEILING * shard):
        found.add(dearest := dearer.pop())
        held -= sum(modules[dearest])
    return found


def without_modules(plan: dict[str, Any], left: set[str], budget: float) -> dict[str, Any]:
    """Place the whole mutants of a plan again without those of the given modules."""
    costs = {name: cost for name, cost in plan["costs"].items() if name.rpartition(".")[0] not in left}
    return {**files_together(plan_shards(costs, budget=budget), budget), "by_file": True}


def within_budget(plan: dict[str, Any], budget: float, again: Callable[[set[str]], dict[str, Any]]) -> dict[str, Any]:
    """Leave the dearest files of a gate's plan over budget for the next gate, so this one still grades the others."""
    whole = plan
    left: set[str] = set()
    while plan.get("by_file") and budget_overrun(plan, budget) and (dear := too_dear(plan, budget)):
        left |= dear
        plan = again(left)
    if not left:
        return plan
    print(f"::warning title=Mutation files left for the next gate::Over the shard budget: {', '.join(sorted(left))}")
    dropped: dict[str, list[int]] = {
        name: [] for name, held in whole["assignments"].items() if held == [] or name.rpartition(".")[0] in left
    }
    return {**whole, **plan, "assignments": {**plan["assignments"], **dropped}, "left": sorted(left)}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bases", required=True)
    parser.add_argument("--stats", type=Path, required=True)
    parser.add_argument("--budget", type=float, default=1080)
    args = parser.parse_args()
    root = Path.cwd()
    changes = discover_changes(root, args.bases.split(","), "HEAD")
    planned = root / ".mutation-selection.json"
    selection = json.loads(planned.read_text()) if planned.is_file() else None
    selected = {
        path: (lines, tests)
        for path, lines in changes.items()
        if (tests := selection[path] if selection is not None else select_tests(root, Path(path)))
    }
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    refined: dict[str, Any] = refine_plan(root, selected, SharedStats(args.stats, head))
    plan = (
        refined
        if refined.get("splits")
        else within_budget(refined, args.budget, lambda left: without_modules(refined, left, args.budget))
    )
    if plan.get("by_file"):
        from scripts.ci_mutation.continuation import bounded

        plan = bounded(plan, args.budget)
    (args.stats / "plan.json").write_text(json.dumps(plan))
    print(f"Measured mutation worker seconds: {plan['estimated_worker_seconds']:.1f}")
    print(f"Measured mutation shards: {plan['shards']}; assigned mutants: {len(plan['assignments'])}")
    if overrun := budget_overrun(plan, args.budget):
        if not plan["splits"] or overrun.startswith("Mutant "):
            print(f"::error title=Mutation plan over budget::{overrun}")
            return 1
        print(f"Before the early stage: {overrun} The replan grades the budget after the early stage.")
    if output := os.environ.get("GITHUB_OUTPUT"):
        with Path(output).open("a") as stream:
            stream.write(f"shards={json.dumps(list(range(plan['shards'])))}\n")
            stream.write(f"probe={json.dumps(bool(plan['splits']))}\n")
            if plan["splits"]:
                stream.write(f"probe_shards={json.dumps(list(range(plan.get('probe_shards', plan['shards']))))}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
