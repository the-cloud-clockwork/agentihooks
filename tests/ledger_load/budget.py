"""Grade the absolute load budget once for the whole proof: the median over the five load shards of each budgeted
measure taken alone, base and head, within the tolerance computed from recorded same code runs alone and capped. The
shards repeat one load, so no single shard decides; fewer than five measured shards is red."""

import argparse
import json
from pathlib import Path
from statistics import median

from tests.ledger_load import shard

SHARDS = 5
SIDES = ("base-alone", "head-alone")
UNFIT = "this environment is unfit to grade the absolute budget"


def alone_measures(folder: Path) -> dict[str, dict]:
    """The graded measure of each run taken alone in one load-pair folder, empty when it printed none with a budget."""
    found = {}
    for side in SIDES:
        path = folder / f"{side}.log"
        runs = shard.measures(path.read_text()) if path.exists() else []
        found[side] = runs[-1] if runs and "budget" in runs[-1] else {}
    return found


def unmeasured(shards: list[dict[str, dict]]) -> list[str]:
    """Why the shards cannot set a median: fewer than five, or a budgeted measure a run alone did not measure."""
    problems = [] if len(shards) == SHARDS else [f"{len(shards)} load shards were given, the median needs {SHARDS}"]
    for side in SIDES:
        for key, _, label in shard.BUDGETED:
            count = sum(1 for found in shards if found[side].get(key) is not None)
            if count < SHARDS:
                problems.append(f"{label} was measured {side} on {count} of {SHARDS} load shards")
    return problems


def medians(shards: list[dict[str, dict]], side: str) -> dict:
    """Each budgeted measure's median over the shards for one side, against the strictest budget any shard printed."""
    runs = [found[side] for found in shards]
    return {
        **{key: median(run[key] for run in runs) for key, _, _ in shard.BUDGETED},
        "budget": {limit: min(run["budget"][limit] for run in runs) for _, limit, _ in shard.BUDGETED},
    }


def grade(shards: list[dict[str, dict]], history: dict) -> tuple[list[str], list[str]]:
    """The problems that turn the budget red and the notes that print every median: red when head's median exceeds the
    budget within the tolerance, and red as an unfit environment, never a head regression, when base's median does,
    the tolerance is missing or past its cap, or fewer than five shards measured."""
    if missing := unmeasured(shards):
        return missing, []
    tolerance = shard.alone_tolerance(history)
    if tolerance is None:
        return ["no recorded same code alone run sets the budget tolerance"], []
    if tolerance > shard.TOLERANCE_CAP:
        return [
            f"recorded same code runs alone overshoot the budget by {tolerance}x, past the {shard.TOLERANCE_CAP}x"
            f" cap: {UNFIT}"
        ], []
    found = {side: medians(shards, side) for side in SIDES}
    notes = [
        f"{side} {label}: median {found[side][key]:.3f} of {[found_[side][key] for found_ in shards]}, budget"
        f" {found[side]['budget'][limit]} x {tolerance}"
        for side in SIDES
        for key, limit, label in shard.BUDGETED
    ]
    if base := shard.over(found["base-alone"], tolerance):
        return [f"base median alone exceeded the absolute budget ({'; '.join(base)}): {UNFIT}"], notes
    return [
        f"head median alone exceeded the absolute budget: {problem}"
        for problem in shard.over(found["head-alone"], tolerance)
    ], notes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pairs", type=Path, nargs="+", required=True, help="the downloaded load-pair folders")
    parser.add_argument("--history", type=Path, default=shard.HISTORY)
    args = parser.parse_args(argv)
    shards = [alone_measures(folder) for folder in args.pairs if folder.is_dir()]
    absent = [f"{folder} holds no load shard" for folder in args.pairs if not folder.is_dir()]
    problems, notes = grade(shards, json.loads(args.history.read_text()))
    problems = [*absent, *problems]
    for note in notes:
        print(f"::notice::{note}")
    for problem in problems:
        print(f"::error::{problem}")
    print(f"budget grade: {'red' if problems else 'green'}")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
