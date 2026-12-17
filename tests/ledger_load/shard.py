"""Grade one load shard against a base of the same architecture measured on the same runner: head over base ratios of
the side by side runs, bounded by recorded same architecture pairs, and the absolute budget on runs taken alone."""

import argparse
import json
from pathlib import Path

from tests.ledger_load.paired import MEASURE

HISTORY = Path(__file__).with_name("load_ratio_history.json")
GRADED = (("cpu_ms_per_request", "server CPU per request"), ("write_p95_s", "write p95"))
RUNS = ("base", "head", "base-alone", "head-alone")


def measures(log: str) -> list[dict]:
    """Every measure line of one run's log, its first measure first and any lone repeat after it."""
    return [json.loads(line) for line in log.splitlines() if line.startswith(MEASURE)]


def ratio_bounds(history: dict) -> dict[str, float]:
    """Per graded measure every recorded pair carries, the widest head over base ratio of the recorded pairs times
    their spread, the widest ratio over the narrowest: head may sit one full recorded spread above the worst pair."""
    pairs = [pair for run in history["runs"].values() for pair in run]
    bounds = {}
    for key, _ in GRADED:
        if pairs and all(key in side for pair in pairs for side in pair):
            ratios = [head[key] / base[key] for base, head in pairs]
            bounds[key] = round(max(ratios) ** 2 / min(ratios), 2)
    return bounds


def unlabelled(name: str, runs: list[dict]) -> list[str]:
    """Why one run's measures cannot be graded: none printed, or one without its problems and budget breaches."""
    if not runs:
        return [f"the {name} run printed no load measure"]
    if any("breaches" not in run or "problems" not in run for run in runs):
        return [f"the {name} run printed a load measure that names no problems and budget breaches"]
    return []


def unexplained(name: str, runs: list[dict], exited: bool) -> list[str]:
    """A gate that exited non-zero must name why in its graded measure; an exit no problem explains is red."""
    if exited and runs and not runs[-1].get("problems"):
        return [f"the {name} load gate exited non-zero though its graded measure names no problem"]
    return []


def ratios(base: dict, head: dict, bounds: dict[str, float]) -> tuple[list[str], list[str]]:
    """The head over base ratio of each graded measure taken side by side, red past its bound."""
    problems, notes = [], []
    for key, label in GRADED:
        before, after = base.get(key), head.get(key)
        if before is None or after is None:
            problems.append(f"{label} was not measured side by side on both base and head")
            continue
        if before <= 0:
            problems.append(f"base measured {label} {before}, so no head over base ratio exists")
            continue
        if key not in bounds:
            problems.append(f"no recorded same architecture pair bounds {label}")
            continue
        ratio = after / before
        notes.append(f"{label}: base {before:.3f}, head {after:.3f}, head over base {ratio:.3f}x, bound {bounds[key]}x")
        if ratio > bounds[key]:
            problems.append(
                f"head {label} is {ratio:.3f}x base on this runner, beyond the {bounds[key]}x bound of the recorded"
                " same architecture pairs"
            )
    return problems, notes


def budget(base_alone: dict, head_alone: dict) -> tuple[list[str], str]:
    """The absolute budget graded on the runs taken alone: red when head alone breaks it, and failed closed when base
    alone breaks it, since then this runner cannot grade the budget."""
    if base_alone["breaches"]:
        breaches = "; ".join(base_alone["breaches"])
        return (
            [
                f"base alone broke the absolute budget ({breaches}), so this runner cannot grade it and the shard fails closed"
            ],
            "base alone broke the absolute budget",
        )
    head = [f"head-alone: {breach}" for breach in head_alone["breaches"]]
    return head, "base alone held the absolute budget, so head alone is graded against it"


def grade(logs: dict[str, str], bounds: dict[str, float], exited: tuple[str, ...] = ()) -> tuple[list[str], list[str]]:
    """The problems that turn the shard red and the notes that say how it was graded. The ratio compares the side by
    side first measures; faults of every head run are always red; the absolute budget grades the runs taken alone."""
    runs = {name: measures(logs.get(name, "")) for name in RUNS}
    if missing := [problem for name in RUNS for problem in unlabelled(name, runs[name])]:
        return missing, []
    problems = [problem for name in RUNS for problem in unexplained(name, runs[name], name in exited)]
    found, notes = ratios(runs["base"][0], runs["head"][0], bounds)
    problems += found
    for name in ("head", "head-alone"):
        graded = runs[name][-1]
        problems += [f"{name}: {problem}" for problem in graded["problems"] if problem not in graded["breaches"]]
    if contended := runs["base"][0]["breaches"] + runs["head"][0]["breaches"]:
        notes.append(f"side by side budget breaches are graded by the runs alone instead: {'; '.join(contended)}")
    breached, note = budget(runs["base-alone"][-1], runs["head-alone"][-1])
    return problems + breached, [*notes, note]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in RUNS:
        parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument("--history", type=Path, default=HISTORY)
    parser.add_argument("--exited", nargs="*", choices=RUNS, default=[], help="runs whose load gate exited non-zero")
    args = parser.parse_args(argv)
    bounds = ratio_bounds(json.loads(args.history.read_text()))
    paths: dict[str, Path] = {name: getattr(args, name.replace("-", "_")) for name in RUNS}
    logs = {name: path.read_text() if path.exists() else "" for name, path in paths.items()}
    problems, notes = grade(logs, bounds, tuple(args.exited))
    print(json.dumps({"bounds": bounds, "history": str(args.history)}))
    for note in notes:
        print(f"::notice::{note}")
    for problem in problems:
        print(f"::error::{problem}")
    print(f"shard grade: {'red' if problems else 'green'}")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
