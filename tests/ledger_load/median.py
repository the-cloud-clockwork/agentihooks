import argparse
import json
from pathlib import Path
from statistics import median

from scripts import ci_load_ratio
from tests.ledger_load import shard


def grade(folders: list[Path], history: dict) -> tuple[list[str], list[str]]:
    bounds = shard.ratio_bounds(history)
    problems, notes = [], []
    for key, label in shard.GRADED:
        ratios = []
        for folder in folders:
            sides = []
            for name in ("base", "head"):
                path = folder / f"{name}.log"
                runs = shard.measures(path.read_text()) if path.exists() else []
                sides.append(runs[0] if runs else {})
            found, missing = shard.ratio(sides[0], sides[1], key, label)
            ratios.append(found)
            problems.extend(f"{folder.name}: {problem}" for problem in missing)
        if key not in bounds:
            problems.append(f"no recorded same code pair bounds {label}")
            continue
        problems.extend(ci_load_ratio.grade(ratios, bounds[key]))
        measured = [ratio for ratio in ratios if ratio is not None]
        if measured:
            notes.append(f"{label}: median {median(measured):.3f}x of {ratios}, bound {bounds[key]}x")
    return problems, notes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--pairs", type=Path, nargs="+", required=True)
    parser.add_argument("--history", type=Path, default=shard.HISTORY)
    args = parser.parse_args(argv)
    problems, notes = grade(args.pairs, json.loads(args.history.read_text()))
    for note in notes:
        print(f"::notice::{note}")
    for problem in problems:
        print(f"::error::{problem}")
    print(f"median ratio grade: {'red' if problems else 'green'}")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
