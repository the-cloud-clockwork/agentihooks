import json
from collections import defaultdict
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

REPORT_SECONDS = 60.0


def completed(root: Path) -> set[str]:
    from scripts.ci_mutation.kept import PLAN, SETTLED

    path = root / PLAN
    rows: dict[str, list[dict[str, Any]]] = json.loads(path.read_text()).get("rows", {}) if path.is_file() else {}
    return {row["name"] for found in rows.values() for row in found if row["status"] in SETTLED}


def joined(newest: list[dict[str, Any]], older: list[dict[str, Any]]) -> list[dict[str, Any]]:
    from scripts.ci_mutation.kept import SETTLED

    rows = {row["name"]: row for row in newest}
    for row in older:
        prior = rows.get(row["name"])
        if prior is None or prior.get("pending") and row["status"] in SETTLED:
            rows[row["name"]] = row
    return list(rows.values())


def retained(
    reports: list[dict[str, Any]], whole: Mapping[str, list[dict[str, Any]]]
) -> dict[str, list[dict[str, Any]]]:
    from scripts.ci_mutation.kept import SETTLED
    from scripts.ci_mutation.merge import whole_row

    expected = {name: entry for report in reports for name, entry in report.get("expected", {}).items()}
    found: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for report in reports:
        for entry in [*report.get("graded", []), *report.get("units", []), *report.get("partial", [])]:
            for row in entry["rows"]:
                found[row["name"]].append(row)
    rows: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for name, entry in expected.items():
        result: dict[str, Any]
        units = found[name]
        if entry["units"] > 0 and len(units) == entry["units"] and all(row["status"] in SETTLED for row in units):
            result = whole_row(units)
        else:
            result = {"name": name, "status": "not checked", "pending": True, "lines": [], "fingerprint": ""}
        rows[entry["path"]].append(result)
    return {**whole, **rows}


def bounded(plan: dict[str, Any], budget: float) -> dict[str, Any]:
    from scripts.ci_mutation.measured import assign_units, files_together
    from scripts.ci_mutation.plan import MAX_SHARD_CEILING, shard_capacity

    room = max(0.0, shard_capacity(plan["workers"], budget - REPORT_SECONDS))
    active: dict[str, float] = {name: cost for name, cost in plan["costs"].items() if plan["assignments"][name] != []}
    unit_costs: dict[str, list[float]] = {
        name: found for name, found in plan.get("unit_costs", {}).items() if name in active
    }
    if plan.get("by_file") and room > 0 and max(plan["shard_worker_seconds"]) > room:
        items: list[tuple[float, str, int | None]] = [
            (cost, name, None) for name, cost in active.items() if name not in unit_costs
        ]
        items += [(cost, name, position) for name, found in unit_costs.items() for position, cost in enumerate(found)]
        idle: dict[str, list[int]] = {name: [] for name, owner in plan["assignments"].items() if owner == []}
        for count in range(plan["shards"], MAX_SHARD_CEILING + 1):
            placed, loads = assign_units(items, unit_costs, count)
            if max(loads) <= room:
                packed = files_together(
                    {
                        **plan,
                        "shards": count,
                        "assignments": placed,
                        "costs": active,
                        "unit_costs": unit_costs,
                        "shard_worker_seconds": loads,
                        "estimated_worker_seconds": sum(active.values()),
                    },
                    budget - REPORT_SECONDS,
                )
                plan = {**packed, "assignments": {**idle, **packed["assignments"]}}
                break
    loads = [0.0] * plan["shards"]
    assignments: dict[str, Any] = {}
    chosen: set[str] = set()
    left = set(plan.get("left", []))
    units = plan.get("unit_costs", {})
    for name, owner in plan["assignments"].items():
        if owner == []:
            assignments[name] = []
            continue
        owners: list[int] = cast("list[int]", owner) if isinstance(owner, list) else [owner]
        costs = units.get(name, [plan["costs"][name]])
        added = list(loads)
        for index, cost in zip(owners, costs, strict=True):
            added[index] += cost
        if max(added) <= room:
            assignments[name] = owner
            chosen.add(name)
            loads = added
        else:
            assignments[name] = []
            left.add(name.rpartition(".")[0])
    return {
        **plan,
        "assignments": assignments,
        "costs": {name: cost for name, cost in plan["costs"].items() if name in chosen},
        "unit_costs": {name: costs for name, costs in units.items() if name in chosen},
        "shard_worker_seconds": loads,
        "estimated_worker_seconds": sum(loads),
        "left": sorted(left),
    }
