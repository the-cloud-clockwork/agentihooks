"""Grade one load shard against a base of the same architecture measured on the same runner: the head over base server
CPU per request ratio of the side by side runs, bounded by recorded same code pairs, and the absolute budget on runs
taken alone, within a tolerance computed from recorded same code runs alone and capped."""

import argparse
import json
from pathlib import Path

from tests.ledger_load.paired import MEASURE

HISTORY = Path(__file__).with_name("load_ratio_history.json")
GRADED = (("cpu_ms_per_request", "server CPU per request"),)
REPORTED = (("write_p95_s", "write p95"),)
BUDGETED = (
    ("busiest_cores", "cores", "server CPU"),
    ("read_busiest_cores", "read_cores", "read server CPU"),
    ("write_p95_s", "write_p95_s", "write p95"),
)
TOLERANCE_CAP = 1.10
FAILED_CLOSED = "base exceeded the absolute budget alone"
FAILED_CLOSED_EXIT = 3
RUNS = ("base", "head", "base-alone", "head-alone")


def measures(log: str) -> list[dict]:
    """Every measure line of one run's log, its first measure first and any lone repeat after it."""
    return [json.loads(line) for line in log.splitlines() if line.startswith(MEASURE)]


def pairs(history: dict, kind: str) -> list[list[dict]]:
    """Every recorded base and head pair of one kind, side by side runs or runs alone, across the recorded runs."""
    return [pair for run in history.get(kind, {}).values() for pair in run]


def ratio_bounds(history: dict) -> dict[str, float]:
    """Per graded measure every recorded side by side pair carries, the widest head over base ratio times the spread,
    the widest ratio over the narrowest: head may sit one full recorded spread above the worst same code pair."""
    recorded = pairs(history, "runs")
    bounds = {}
    for key, _ in GRADED:
        if recorded and all(key in side for pair in recorded for side in pair):
            ratios = [head[key] / base[key] for base, head in recorded]
            bounds[key] = round(max(ratios) ** 2 / min(ratios), 2)
    return bounds


def overshoot(run: dict) -> float:
    """How far one run measured alone sits over its absolute budget: the largest measure over its budget."""
    found = [run[key] / run["budget"][limit] for key, limit, _ in BUDGETED if run.get(key) is not None]
    return max(found, default=0.0)


def alone_tolerance(history: dict) -> float | None:
    """The widest overshoot of the absolute budget by same code measured alone in the recorded runs, at least 1.0; None
    when no same code alone run is recorded."""
    recorded = [side for pair in pairs(history, "alone") for side in pair]
    if not recorded:
        return None
    return round(max(1.0, *(overshoot(side) for side in recorded)), 3)


def unlabelled(name: str, runs: list[dict]) -> list[str]:
    """Why one run's measures cannot be graded: none printed, or one without its problems, breaches and budget."""
    if not runs:
        return [f"the {name} run printed no load measure"]
    if any(not {"breaches", "problems", "budget"} <= run.keys() for run in runs):
        return [f"the {name} run printed a load measure that names no problems, budget breaches and budget"]
    return []


def unexplained(name: str, runs: list[dict], exited: bool) -> list[str]:
    """A gate that exited non-zero must name why in its graded measure; an exit no problem explains is red."""
    if exited and runs and not runs[-1].get("problems"):
        return [f"the {name} load gate exited non-zero though its graded measure names no problem"]
    return []


def ratio(base: dict, head: dict, key: str, label: str) -> tuple[float | None, list[str]]:
    before, after = base.get(key), head.get(key)
    if before is None or after is None:
        return None, [f"{label} was not measured side by side on both base and head"]
    if before <= 0:
        return None, [f"base measured {label} {before}, so no head over base ratio exists"]
    return after / before, []


def ratios(base: dict, head: dict, bounds: dict[str, float]) -> tuple[list[str], list[str]]:
    """The head over base ratio of each graded measure taken side by side, red past its bound; the reported measures
    are printed and never graded."""
    problems, notes = [], []
    for key, label in GRADED:
        found, missing = ratio(base, head, key, label)
        if found is None:
            problems += missing
        elif key not in bounds:
            problems.append(f"no recorded same code pair bounds {label}")
        else:
            notes.append(
                f"{label}: base {base[key]:.3f}, head {head[key]:.3f}, head over base {found:.3f}x, bound {bounds[key]}x"
            )
            if found > bounds[key]:
                problems.append(
                    f"head {label} is {found:.3f}x base on this runner, beyond the {bounds[key]}x bound of the recorded"
                    " same code pairs"
                )
    for key, label in REPORTED:
        found, _ = ratio(base, head, key, label)
        if found is not None:
            notes.append(f"{label} is reported, not graded: head over base {found:.3f}x side by side")
    return problems, notes


def over(run: dict, tolerance: float) -> list[str]:
    """Each budgeted measure of a run taken alone that exceeds its budget times the tolerance."""
    return [
        f"{label} {run[key]:.3f} over {run['budget'][limit]} x {tolerance}"
        for key, limit, label in BUDGETED
        if run.get(key) is not None and run[key] > run["budget"][limit] * tolerance
    ]


def budget(base_alone: dict, head_alone: dict, tolerance: float | None) -> tuple[list[str], str]:
    """The absolute budget graded on the runs taken alone, within the recorded same code tolerance: red when head alone
    exceeds it, failed closed when base alone exceeds it, and red when the tolerance is missing or past its cap."""
    if tolerance is None:
        return ["no recorded same code alone run sets the budget tolerance"], "the absolute budget was not graded"
    if tolerance > TOLERANCE_CAP:
        return (
            [
                f"recorded same code runs alone overshoot the budget by {tolerance}x, past the {TOLERANCE_CAP}x cap: this"
                " environment is unfit to grade the absolute budget"
            ],
            "the absolute budget was not graded",
        )
    if base := over(base_alone, tolerance):
        return (
            [f"{FAILED_CLOSED} ({'; '.join(base)}), so the shard fails closed: not a head regression"],
            f"base alone exceeded the budget within the {tolerance}x same code tolerance",
        )
    head = [f"head alone exceeded the absolute budget: {problem}" for problem in over(head_alone, tolerance)]
    return head, f"base alone held the budget, so head alone is graded within the {tolerance}x same code tolerance"


def grade(logs: dict[str, str], history: dict, exited: tuple[str, ...] = ()) -> tuple[list[str], list[str]]:
    """The problems that turn the shard red and the notes that say how it was graded: the side by side CPU per request
    ratio, faults of every head run, and the absolute budget on the runs taken alone."""
    runs = {name: measures(logs.get(name, "")) for name in RUNS}
    if missing := [problem for name in RUNS for problem in unlabelled(name, runs[name])]:
        return missing, []
    problems = [problem for name in RUNS for problem in unexplained(name, runs[name], name in exited)]
    found, notes = ratios(runs["base"][0], runs["head"][0], ratio_bounds(history))
    problems += found
    for name in ("head", "head-alone"):
        graded = runs[name][-1]
        problems += [f"{name}: {problem}" for problem in graded["problems"] if problem not in graded["breaches"]]
    if contended := runs["base"][0]["breaches"] + runs["head"][0]["breaches"]:
        notes.append(f"side by side budget breaches are graded by the runs alone instead: {'; '.join(contended)}")
    breached, note = budget(runs["base-alone"][-1], runs["head-alone"][-1], alone_tolerance(history))
    return problems + breached, [*notes, note]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in RUNS:
        parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument("--history", type=Path, default=HISTORY)
    parser.add_argument("--exited", nargs="*", choices=RUNS, default=[], help="runs whose load gate exited non-zero")
    args = parser.parse_args(argv)
    history = json.loads(args.history.read_text())
    paths: dict[str, Path] = {name: getattr(args, name.replace("-", "_")) for name in RUNS}
    logs = {name: path.read_text() if path.exists() else "" for name, path in paths.items()}
    problems, notes = grade(logs, history, tuple(args.exited))
    summary = {"bounds": ratio_bounds(history), "alone_tolerance": alone_tolerance(history), "cap": TOLERANCE_CAP}
    print(json.dumps({**summary, "history": str(args.history)}))
    for note in notes:
        print(f"::notice::{note}")
    for problem in problems:
        print(f"::error::{problem}")
    print(f"shard grade: {'red' if problems else 'green'}")
    if problems and all(problem.startswith(FAILED_CLOSED) for problem in problems):
        return FAILED_CLOSED_EXIT
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
