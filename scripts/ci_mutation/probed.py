import argparse
import json
import os
from pathlib import Path
from typing import Any

from scripts.ci_mutation.killers import KillMemory
from scripts.ci_mutation.measured import budget_overrun, files_together, plan_shards, within_budget
from scripts.ci_mutation.mutant_shards import function_name
from scripts.ci_mutation.plan import SHARD_SETUP_SECONDS
from scripts.ci_mutation.probe import merge_probes, plan_fingerprint

SHARD_WALL_SECONDS = 360.0
FILE_FILL = 0.9


def survivor_units(plan: dict[str, Any], name: str, memory: KillMemory | None) -> list[float]:
    """Price each unit of a mutant its head left alive by its slice alone, since the shard skips the head."""
    split = plan["splits"][function_name(name)]
    head = 1.25 * split.get("head_seconds", 0.0)
    units: list[float] = []
    for tests, cost in zip(split["slices"], split["costs"], strict=True):
        observed = memory.cost(name, tests) if memory is not None else None
        units.append(observed if observed is not None else cost - head)
    return units


def beside_files(settled: list[str], shards: dict[str, Any]) -> dict[str, int]:
    """Place each mutant the early stage settled on a shard that holds its file, or a file of such mutants on one."""
    placed: dict[str, int | list[int]] = shards["assignments"]
    homes: dict[str, int] = {}
    for name, held in placed.items():
        homes.setdefault(name.rpartition(".")[0], held[0] if isinstance(held, list) else held)
    others = sorted({name.rpartition(".")[0] for name in settled} - homes.keys())
    homes.update({module: index % shards["shards"] for index, module in enumerate(others)})
    return {name: homes[name.rpartition(".")[0]] for name in settled}


def probed_plan(plan: dict[str, Any], budget: float, memory: KillMemory | None = None) -> dict[str, Any]:
    """Size shards of whole mutants and survivor slices for the lowest stage wall, six minutes per job when it fits."""
    results = plan["probe"]["results"]
    survivors = sorted(
        name
        for name in plan["costs"]
        if function_name(name) in plan["splits"] and results.get(name) in (None, "survived")
    )
    settled = sorted(name for name, status in results.items() if status != "survived")
    unit_costs = {
        name: survivor_units(plan, name, memory)
        if name in results
        else plan.get("unit_costs", {}).get(name, plan["splits"][function_name(name)]["costs"])
        for name in survivors
    }
    costs = {name: cost for name, cost in plan["costs"].items() if name not in results}
    costs.update({name: sum(units) for name, units in unit_costs.items()})
    splits = {function_name(name): plan["splits"][function_name(name)] for name in survivors}
    remaining = budget - plan["probe"]["seconds"]
    wall = min(remaining, SHARD_WALL_SECONDS)
    room = remaining
    if plan.get("by_file"):
        room = SHARD_SETUP_SECONDS + FILE_FILL * (remaining - SHARD_SETUP_SECONDS)
    shards = plan_shards(costs, splits=splits, unit_costs=unit_costs, budget=room, wall=wall)
    spread = {name: index % shards["shards"] for index, name in enumerate(settled)}
    if plan.get("by_file"):
        shards = files_together(shards, room)
        spread = beside_files(settled, shards)
    idle = {name: held for name, held in plan["assignments"].items() if held == []}
    replanned = {
        **plan,
        **shards,
        "assignments": {**idle, **shards["assignments"], **spread},
        "costs": {**shards["costs"], **dict.fromkeys(settled, 0.0)},
        "unit_costs": unit_costs,
        "splits": plan["splits"],
    }
    return {**replanned, "probe": {**plan["probe"], "plan": plan_fingerprint(replanned)}}


def without_files(plan: dict[str, Any], left: set[str]) -> dict[str, Any]:
    """Return a probed plan without the mutants of the given modules and their early results."""

    def rest(values: dict[str, Any]) -> dict[str, Any]:
        return {name: value for name, value in values.items() if name.rpartition(".")[0] not in left}

    return {**plan, "costs": rest(plan["costs"]), "probe": {**plan["probe"], "results": rest(plan["probe"]["results"])}}


def fitted_plan(plan: dict[str, Any], budget: float, memory: KillMemory | None = None) -> dict[str, Any]:
    """Size the shards and leave the files they cannot hold in the time the early stage left for the next gate."""
    fitted = within_budget(
        probed_plan(plan, budget, memory),
        budget - plan["probe"]["seconds"],
        lambda left: probed_plan(without_files(plan, left), budget, memory),
    )
    if fitted.get("by_file"):
        from scripts.ci_mutation.continuation import bounded

        finished = {name: 0 for name, status in plan["probe"]["results"].items() if status == "killed"}
        fitted = {
            **fitted,
            "assignments": {**fitted["assignments"], **finished},
            "costs": {**fitted["costs"], **dict.fromkeys(finished, 0.0)},
        }
        fitted = bounded(fitted, budget - plan["probe"]["seconds"])
    return {**fitted, "probe": {**plan["probe"], "plan": plan_fingerprint(fitted)}}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--stats", type=Path, required=True)
    parser.add_argument("--budget", type=float, default=1080)
    args = parser.parse_args()
    path = args.stats / "plan.json"
    records = [json.loads(found.read_text()) for found in sorted(args.stats.glob("probe-*.json"))]
    merged = merge_probes(json.loads(path.read_text()), records)
    plan = fitted_plan(merged, args.budget, KillMemory(args.stats / "killers"))
    path.write_text(json.dumps(plan))
    killed = sum(status == "killed" for status in plan["probe"]["results"].values())
    print(f"Early mutation kills: {killed} of {len(plan['probe']['results'])} split mutants")
    print(f"Probed mutation worker seconds: {plan['estimated_worker_seconds']:.1f}; probed shards: {plan['shards']}")
    if overrun := budget_overrun(plan, args.budget - plan["probe"]["seconds"]):
        print(f"::error title=Mutation plan over budget::{overrun}")
        return 1
    if output := os.environ.get("GITHUB_OUTPUT"):
        with Path(output).open("a") as stream:
            stream.write(f"shards={json.dumps(list(range(plan['shards'])))}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
