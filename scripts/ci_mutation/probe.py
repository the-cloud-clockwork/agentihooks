import argparse
import ast
import hashlib
import json
import math
import os
import shutil
import subprocess
import time
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

from scripts.ci_mutation.mutant_shards import function_name, holds
from scripts.ci_mutation.stats import SharedStats

SHARD_PLAN = "shard-plan.json"
GRADED = frozenset({"killed", "survived", "no tests"})


def plan_fingerprint(plan: dict[str, Any]) -> str:
    content = {key: value for key, value in plan.items() if key != "probe"}
    return hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()


def probe_plan(plan: dict[str, Any], shard: tuple[int, int]) -> dict[str, Any]:
    if shard[1] != plan.get("probe_shards", plan["shards"]) or not 0 <= shard[0] < shard[1]:
        raise ValueError("early mutation shard does not match the measured plan")
    names = sorted(
        name
        for name, owner in plan["assignments"].items()
        if function_name(name) in plan["splits"] and (owner != [] or not plan.get("by_file"))
    )
    assignments = {name: [] for name in plan["assignments"]}
    assignments.update({name: index % shard[1] for index, name in enumerate(names)})
    return {
        **{key: value for key, value in plan.items() if key != "probe"},
        "shards": shard[1],
        "assignments": assignments,
        "probe_mode": True,
    }


def probe_results(plan: dict) -> tuple[dict[str, str], float]:
    if "probe" not in plan:
        return {}, 0
    probe = plan["probe"]
    expected = {name for name in plan["assignments"] if function_name(name) in plan["splits"]}
    seconds = probe["seconds"]
    if (
        probe["plan"] != plan_fingerprint(plan)
        or set(probe["results"]) - expected
        or (set(probe["results"]) != expected and not plan.get("by_file"))
        or set(probe["results"].values()) - GRADED
        or not math.isfinite(seconds)
        or seconds < 0
    ):
        raise ValueError("early mutation results are stale, incomplete or invalid")
    return probe["results"], seconds


def read_probe_results(path: Path) -> tuple[dict[str, str], float]:
    return probe_results(json.loads(path.read_text())) if path.is_file() else ({}, 0)


def mark_probe_results(work: Path, results: dict) -> dict:
    early, _ = read_probe_results(work / SHARD_PLAN)
    for values in results.values() if early else ():
        for row in values:
            if early.get(row["name"]) == "killed":
                row["reused_early_kill"] = True
    return results


def reuse_kills(run_tests: Callable[..., int], early: dict[str, str]) -> Callable[..., int]:
    def run_cached(self: object, *, mutant_name: str | None, tests: list[str]) -> int:
        if mutant_name is not None and early.get(mutant_name) == "killed":
            return 1
        if (
            mutant_name is None
            and not tests
            and os.environ.get("MUTANT_UNDER_TEST") == "fail"
            and "killed" in early.values()
        ):
            return 1
        return run_tests(self, mutant_name=mutant_name, tests=tests)

    return run_cached


def worker_failure(work: Path, reason: str) -> RuntimeError:
    log = work / "run.log"
    detail = log.read_text()[-12000:] if log.is_file() else ""
    return RuntimeError(f"early mutation failed: {reason}\n{detail}")


def refusals(owned: set[str], rows: dict[str, str], seconds: float, budget: float) -> str:
    """Name every reason an early shard's grading is refused, or return an empty string when it is complete."""
    statuses = Counter(status for status in rows.values() if status not in GRADED)
    parts = [", ".join(f"{count} {status}" for status, count in sorted(statuses.items()))] if statuses else []
    if owned - set(rows):
        parts.append(f"{len(owned - set(rows))} without a result")
    if set(rows) - owned:
        parts.append(f"{len(set(rows) - owned)} not assigned to this shard")
    if seconds > budget:
        parts.append(f"ran {seconds:.1f} s, over its {budget:.1f} s budget")
    return "; ".join(parts)


def merge_probes(plan: dict[str, Any], records: list[dict[str, Any]]) -> dict[str, Any]:
    total = plan.get("probe_shards", plan["shards"])
    indices = {record["index"] for record in records}
    if (
        len(records) != len(indices)
        or indices - set(range(total))
        or (len(records) != total and not plan.get("by_file"))
    ):
        raise ValueError("early mutation results are missing or duplicated")
    results = {}
    for record in records:
        early = probe_plan(plan, (record["index"], total))
        expected = {name for name, assignment in early["assignments"].items() if holds(assignment, record["index"])}
        if (
            record["plan"] != plan_fingerprint(plan)
            or record["total"] != total
            or set(record["results"]) - expected
            or (set(record["results"]) != expected and not plan.get("by_file"))
            or not math.isfinite(record["seconds"])
            or record["seconds"] < 0
        ):
            raise ValueError("early mutation results do not match their revision, selection or shard")
        results.update(record["results"])
    merged = {
        **plan,
        "probe": {
            "plan": plan_fingerprint(plan),
            "seconds": max((record["seconds"] for record in records), default=0.0),
            "results": results,
        },
    }
    probe_results(merged)
    return merged


def run_probe(root: Path, selected: dict, stats: SharedStats, shard: tuple[int, int], budget: float) -> dict:
    from scripts.ci_mutation.runner import mutate_files

    started = time.monotonic()
    plan = json.loads((stats.folder / "plan.json").read_text())
    early = probe_plan(plan, shard)
    owned = {name for name, assignment in early["assignments"].items() if holds(assignment, shard[0])}
    rows: dict[str, str] = {}
    reasons: list[str] = []
    if owned:
        output = root / ".mutation-probe" / str(shard[0])
        output.mkdir(parents=True, exist_ok=True)
        copied = output / "stats"
        shutil.copytree(stats.folder, copied, dirs_exist_ok=True)
        (copied / "plan.json").write_text(json.dumps(early))
        shared = SharedStats(copied, stats.head)
        groups = [
            [path for path in selected if path != "scripts/ci_mutation/identity.py"],
            [path for path in selected if path == "scripts/ci_mutation/identity.py"],
        ]
        for index, group in enumerate(group for group in groups if group):
            prefixes = tuple(path.removesuffix(".py").replace("/", ".") + "." for path in group)
            if not any(name.startswith(prefixes) for name in owned):
                continue
            work = output / f"group-{index}"
            work.mkdir(exist_ok=True)
            results, reason = mutate_files(
                root, work, {path: selected[path] for path in group}, started + budget, shard, shared.group(index)
            )
            if reason and not plan.get("by_file"):
                raise worker_failure(work, reason)
            reasons.extend([reason] if reason else [])
            rows.update({row["name"]: row["status"] for values in results.values() for row in values})
    seconds = time.monotonic() - started
    refused = refusals(owned, rows, seconds, budget)
    if plan.get("by_file"):
        finished = {name: status for name, status in rows.items() if name in owned and status in GRADED}
        return {
            "plan": plan_fingerprint(plan),
            "index": shard[0],
            "total": shard[1],
            "seconds": seconds,
            "results": finished,
            "unfinished": sorted(owned - finished.keys()),
            "refusal": refused or "; ".join(reasons),
        }
    if refused:
        for name, status in sorted(rows.items()):
            if status not in GRADED:
                print(f"::error::{name} {status}")
        raise ValueError(f"early mutation did not grade its assigned mutants: {refused}")
    return {"plan": plan_fingerprint(plan), "index": shard[0], "total": shard[1], "seconds": seconds, "results": rows}


def main() -> int:
    from scripts.ci_mutation.scope import discover_changes, select_tests

    parser = argparse.ArgumentParser()
    parser.add_argument("--stats", type=Path, required=True)
    parser.add_argument("--bases")
    parser.add_argument("--shard", type=int)
    parser.add_argument("--shards", type=int)
    parser.add_argument("--budget", type=float, default=1080)
    parser.add_argument("--merge", action="store_true")
    args = parser.parse_args()
    plan_path = args.stats / "plan.json"
    if args.merge:
        records = [json.loads(path.read_text()) for path in args.stats.glob("probe-*.json")]
        plan = merge_probes(json.loads(plan_path.read_text()), records)
        plan_path.write_text(json.dumps(plan))
        print(
            f"Shared early mutations: {len(plan['probe']['results'])}; charged seconds: {plan['probe']['seconds']:.3f}"
        )
        return 0
    os.environ["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    root = Path.cwd()
    if os.environ.get("MUTATION_STATS_CACHE"):
        os.environ["MUTATION_STATS_ROOT"] = str(root)
    changes = discover_changes(root, args.bases.split(","), "HEAD")
    planned = root / ".mutation-selection.json"
    selection = json.loads(planned.read_text()) if planned.is_file() else None
    selected = {
        path: (lines, tests)
        for path, lines in changes.items()
        if (tests := selection[path] if selection is not None else select_tests(root, Path(path)))
        if any(
            isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
            for node in ast.walk(ast.parse((root / path).read_text()))
        )
    }
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    record = run_probe(root, selected, SharedStats(args.stats, head), (args.shard, args.shards), args.budget)
    (args.stats / f"probe-{args.shard}.json").write_text(json.dumps(record))
    print(json.dumps(record))
    return int(bool(record.get("refusal")))


if __name__ == "__main__":
    raise SystemExit(main())
