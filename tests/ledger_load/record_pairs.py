"""Record same code load pairs from one Hierarchy CPU proof run's load-pair folders into the shard grade history: the
side by side first measures for the ratio bound and the graded runs alone for the budget tolerance."""

import argparse
import json
from pathlib import Path

from tests.ledger_load import shard

SIDE_BY_SIDE = ("cpu_ms_per_request", "write_p95_s")
ALONE = ("busiest_cores", "read_busiest_cores", "write_p95_s", "budget")


def kept(measure: dict, keys: tuple[str, ...]) -> dict:
    """The recorded keys of one measure, dropping any the run did not measure, with only the budgeted limits."""
    found = {key: measure[key] for key in keys if measure.get(key) is not None}
    if "budget" in found:
        found["budget"] = {limit: found["budget"][limit] for _, limit, _ in shard.BUDGETED}
    return found


def pair(folder: Path) -> tuple[list[dict], list[dict]] | None:
    """One load-pair folder's side by side pair and alone pair, or None when any of its four runs printed no measure."""
    found = {
        name: shard.measures((folder / f"{name}.log").read_text())
        for name in shard.RUNS
        if (folder / f"{name}.log").exists()
    }
    if any(not found.get(name) for name in shard.RUNS):
        return None
    side_by_side = [kept(found[name][0], SIDE_BY_SIDE) for name in ("base", "head")]
    alone = [kept(found[name][-1], ALONE) for name in ("base-alone", "head-alone")]
    return side_by_side, alone


def record(history: dict, run: str, folders: list[Path]) -> dict:
    """The history with one run's complete pairs recorded under its run id, replacing any earlier record of it."""
    found = [found for folder in sorted(folders) if (found := pair(folder))]
    return {
        "runs": {**history.get("runs", {}), run: [side for side, _ in found]},
        "alone": {**history.get("alone", {}), run: [alone for _, alone in found]},
    }


def dump(history: dict) -> str:
    """The history as JSON with one pair per line."""
    lines = ["{"]
    for index, kind in enumerate(("runs", "alone")):
        lines.append(f'  "{kind}": {{')
        runs = list(history.get(kind, {}).items())
        for number, (run, recorded) in enumerate(runs):
            lines.append(f'    "{run}": [')
            lines += [
                f"      {json.dumps(entry)}" + ("," if at < len(recorded) - 1 else "")
                for at, entry in enumerate(recorded)
            ]
            lines.append("    ]" + ("," if number < len(runs) - 1 else ""))
        lines.append("  }" + ("," if index == 0 else ""))
    return "\n".join([*lines, "}"]) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", required=True, help="the Hierarchy CPU proof run id the folders came from")
    parser.add_argument("--history", type=Path, default=shard.HISTORY)
    parser.add_argument("folders", type=Path, nargs="+", help="the run's downloaded load-pair folders")
    args = parser.parse_args(argv)
    history = record(json.loads(args.history.read_text()), args.run, args.folders)
    args.history.write_text(dump(history))
    print(json.dumps({"bounds": shard.ratio_bounds(history), "alone_tolerance": shard.alone_tolerance(history)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
