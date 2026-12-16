"""Grade one load shard: head against the base measured beside it on the same runner, by a head over base ratio
bounded by recorded green pairs, and by the absolute budget only when base held that budget on the runner."""

import argparse
import json
from pathlib import Path

from tests.ledger_load.paired import MEASURE

HISTORY = Path(__file__).with_name("load_ratio_history.json")
GRADED = (("write_p95_s", "write p95"), ("cores", "server CPU"))
SIDES = ("base", "head")


def measures(log: str) -> list[dict]:
    """Every measure line of one side's log, the side by side measure first and any lone repeat after it."""
    return [json.loads(line) for line in log.splitlines() if line.startswith(MEASURE)]


def side(measure: dict) -> dict[str, float | None]:
    """The graded measures of one side: its write p95 and the busiest CPU windows of all its ledger servers, summed."""
    busiest = measure.get("busiest_cores")
    cores = None if busiest is None else busiest + (measure.get("read_busiest_cores") or 0.0)
    return {"write_p95_s": measure.get("write_p95_s"), "cores": cores}


def ratio_bounds(history: dict) -> dict[str, float]:
    """Per graded measure, the widest head over base ratio of the recorded green pairs times their spread, the widest
    ratio over the narrowest: head may sit one full green spread above the worst green pair."""
    pairs = [pair for run in history["runs"].values() for pair in run]
    bounds = {}
    for key, _ in GRADED:
        ratios = [head[key] / base[key] for base, head in pairs]
        bounds[key] = round(max(ratios) ** 2 / min(ratios), 2)
    return bounds


def unlabelled(name: str, runs: list[dict]) -> list[str]:
    """Why one side's measures cannot be graded: none printed, or one without its problems and budget breaches."""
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
        before, after = side(base)[key], side(head)[key]
        if before is None or after is None:
            problems.append(f"{label} was not measured side by side on both base and head")
            continue
        if before <= 0:
            problems.append(f"base measured {label} {before}, so no head over base ratio exists")
            continue
        ratio = after / before
        notes.append(f"{label}: base {before:.3f}, head {after:.3f}, head over base {ratio:.2f}x, bound {bounds[key]}x")
        if ratio > bounds[key]:
            problems.append(
                f"head {label} is {ratio:.2f}x base on this runner, beyond the {bounds[key]}x bound of the recorded"
                " green pairs"
            )
    return problems, notes


def grade(
    base_log: str, head_log: str, bounds: dict[str, float], exited: tuple[str, ...] = ()
) -> tuple[list[str], list[str]]:
    """The problems that turn the shard red and the notes that say how it was graded. The ratio compares the side by
    side measures; faults of head's graded measure are always red; head's absolute budget breaches are red only when
    base's side by side measure held the budget on this runner."""
    base_runs, head_runs = measures(base_log), measures(head_log)
    if missing := unlabelled("base", base_runs) + unlabelled("head", head_runs):
        return missing, []
    base, head, graded = base_runs[0], head_runs[0], head_runs[-1]
    problems, notes = ratios(base, head, bounds)
    problems = [
        *unexplained("base", base_runs, "base" in exited),
        *unexplained("head", head_runs, "head" in exited),
        *problems,
    ]
    problems += [f"head: {problem}" for problem in graded["problems"] if problem not in graded["breaches"]]
    if base["breaches"]:
        notes.append(
            f"base broke the absolute budget on this runner ({'; '.join(base['breaches'])}), so this shard is graded"
            " by the head over base ratio alone"
            + (
                f"; head's own budget breaches ({'; '.join(graded['breaches'])}) are not graded"
                if graded["breaches"]
                else ""
            )
        )
    else:
        notes.append(
            "base held the absolute budget on this runner, so head is graded by the ratio and the absolute budget"
        )
        problems += [f"head: {breach}" for breach in graded["breaches"]]
    return problems, notes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", type=Path, required=True)
    parser.add_argument("--head", type=Path, required=True)
    parser.add_argument("--history", type=Path, default=HISTORY)
    parser.add_argument("--exited", nargs="*", choices=SIDES, default=[], help="sides whose load gate exited non-zero")
    args = parser.parse_args(argv)
    bounds = ratio_bounds(json.loads(args.history.read_text()))
    base_log, head_log = (path.read_text() if path.exists() else "" for path in (args.base, args.head))
    problems, notes = grade(base_log, head_log, bounds, tuple(args.exited))
    print(json.dumps({"bounds": bounds, "history": str(args.history)}))
    for note in notes:
        print(f"::notice::{note}")
    for problem in problems:
        print(f"::error::{problem}")
    print(f"shard grade: {'red' if problems else 'green'}")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
