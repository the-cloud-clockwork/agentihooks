"""Grade head load gate runs against base runs paired on one runner, odd pairs base first, by the order balanced head over base ratio."""

import argparse
import json
from math import ceil, prod
from pathlib import Path
from statistics import median

MARGIN = 1.1
MEASURE = '{"seconds"'
GRADED = (("write_p50_s", "write p50"), ("busiest_cores", "busiest CPU window"))
READ = ("read_busiest_cores", "read server busiest CPU window")
KEYS = dict((*GRADED, READ))
ABSOLUTE = {"read_busiest_cores": "read_cores"}
SIDES = ("base", "head")


def paired_measure(log: str) -> dict | None:
    """The first measure line in the log: the one taken side by side with the other side's, before any repeat the
    gate ran alone after a write p95 breach."""
    lines = [line for line in log.splitlines() if line.startswith(MEASURE)]
    return json.loads(lines[0]) if lines else None


def pair_ratios(pairs: list[tuple[dict, dict]], key: str) -> list[float]:
    return [head[key] / base[key] for base, head in pairs if base.get(key) and head.get(key) is not None]


def balanced_ratio(ratios: list[float]) -> float:
    """The geometric mean of the base first and head first pair medians, so launch order cancels out."""
    medians = [median(group) for group in (ratios[0::2], ratios[1::2]) if group]
    return prod(medians) ** (1 / len(medians))


def same_code_bound(runs: list[list[tuple[dict, dict]]], keys: tuple[tuple[str, str], ...] = GRADED) -> float:
    """The widest single pair ratio of the graded keys, in either direction, of any recorded same code run."""
    ratios = [ratio for pairs in runs for key, _ in keys for ratio in pair_ratios(pairs, key)]
    return max((max(ratio, 1 / ratio) for ratio in ratios if ratio), default=1.0)


def recorded_runs(path: Path) -> list[list[tuple[dict, dict]]]:
    return list(json.loads(path.read_text())["runs"].values())


def within_budget(pairs: list[tuple[dict, dict]], key: str) -> bool:
    """True when the key has an absolute budget and the median head stays within the budget its gate printed, so a
    ratio over the margin alone never fails a head that a slow runner slowed beside its base."""
    limit = ABSOLUTE.get(key)
    return limit is not None and median(head[key] for _, head in pairs) <= pairs[0][1]["budget"][limit]


def regressions(
    pairs: list[tuple[dict | None, dict | None]], margin: float, keys: tuple[tuple[str, str], ...] = GRADED
) -> list[str]:
    problems = [
        f"the {side} run of pair {number} printed no load measure"
        for number, pair in enumerate(pairs, 1)
        for side, run in zip(SIDES, pair)
        if run is None
    ]
    if problems or not pairs:
        return problems or ["no paired runs were given"]
    base_errors, head_errors = (sum(pair[index]["errors"] for pair in pairs) for index in (0, 1))
    if head_errors > base_errors:
        problems.append(f"head had {head_errors} failed requests, base {base_errors}")
    measured = [(base, head) for base, head in pairs if base is not None and head is not None]
    for key, label in keys:
        unmeasured = [
            f"{label} was not measured on the {side} run of pair {number}"
            for number, pair in enumerate(pairs, 1)
            for side, run in zip(SIDES, pair)
            if not run.get(key)
        ]
        if unmeasured:
            problems += unmeasured
        elif (ratio := balanced_ratio(pair_ratios(measured, key))) > margin and not within_budget(measured, key):
            problems.append(f"head {label} order balanced pair ratio {ratio:.2f} exceeds the {margin}x margin")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", type=Path, nargs="+", required=True)
    parser.add_argument("--head", type=Path, nargs="+", required=True)
    parser.add_argument("--margin", type=float, help="defaults to the same code bound, else to MARGIN")
    parser.add_argument("--same-code", type=Path)
    parser.add_argument("--graded", nargs="+", choices=sorted(KEYS), default=[key for key, _ in GRADED])
    args = parser.parse_args(argv)
    keys = tuple((key, KEYS[key]) for key in args.graded)
    if args.margin is None:
        args.margin = (
            ceil(same_code_bound(recorded_runs(args.same_code), keys) * 100) / 100 if args.same_code else MARGIN
        )
    if len(args.base) != len(args.head):
        parser.error("--base and --head must name the same number of runs, one per pair")
    pairs = [
        tuple(paired_measure(path.read_text()) if path.exists() else None for path in pair)
        for pair in zip(args.base, args.head)
    ]
    measured = [pair for pair in pairs if None not in pair]
    bound = same_code_bound(recorded_runs(args.same_code), keys) if args.same_code else None
    ratios = {key: pair_ratios(measured, key) for key, _ in keys}
    print(json.dumps({"pairs": pairs, "ratios": ratios, "margin": args.margin, "same_code_bound": bound}, indent=2))
    problems = regressions(pairs, args.margin, keys)
    if bound is not None and args.margin < bound:
        problems.insert(
            0, f"the margin {args.margin}x is below {bound:.2f}x, the widest pair ratio of the same code runs"
        )
    for problem in problems:
        print(f"::error::{problem}")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
