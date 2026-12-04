import argparse
import json
import os
import subprocess
from pathlib import Path

from scripts.ci_mutation.branch_tests import branch_tests
from scripts.ci_mutation.branch_tests import test_units as test_units
from scripts.ci_mutation.runner import run_gate
from scripts.ci_mutation.scope import discover_changes
from scripts.ci_mutation.stats import SharedStats


def inline_stats(root: Path) -> bool:
    """Tell whether the plan feeds its only mutation shard from its only stats part."""
    path = root / ".mutation-plan.json"
    if not path.is_file():
        return False
    plan = json.loads(path.read_text())
    return plan.get("shards") == 1 and plan.get("stats_parts") == 1


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="origin/dev")
    parser.add_argument("--bases")
    parser.add_argument("--head", default="HEAD")
    parser.add_argument("--output", type=Path, default=Path(".mutation-gate"))
    parser.add_argument("--budget", type=float, default=1080)
    parser.add_argument("--shard", type=int, default=0)
    parser.add_argument("--shards", type=int, default=1)
    parser.add_argument("--stats", type=Path)
    parser.add_argument("--stats-part", type=int)
    parser.add_argument("--stats-parts", type=int, default=1)
    args = parser.parse_args()
    if not 0 <= args.shard < args.shards:
        parser.error(f"--shard {args.shard} is outside 0 to {args.shards - 1}")
    if args.stats_part is not None and not (args.stats and 0 <= args.stats_part < args.stats_parts):
        parser.error(f"--stats-part {args.stats_part} needs --stats and is outside 0 to {args.stats_parts - 1}")
    os.environ["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    root = Path.cwd()
    if args.stats_part is not None and inline_stats(root):
        os.environ.pop("MUTATION_STATS_CACHE", None)
    if os.environ.get("MUTATION_STATS_CACHE"):
        os.environ["MUTATION_STATS_ROOT"] = str(root)
    bases: list[str] | str = args.bases.split(",") if args.bases is not None else args.base
    changes = discover_changes(root, bases, args.head)
    print(f"Changed Python files: {len(changes)}", flush=True)
    first = branch_tests(root, bases[0] if isinstance(bases, list) else bases, args.head) if changes else ()
    print(f"Tests new or changed on the branch, run first: {len(first)}")
    stats = None
    if args.stats:
        head = subprocess.run(["git", "rev-parse", args.head], cwd=root, capture_output=True, text=True, check=True)
        part = None if args.stats_part is None else (args.stats_part, args.stats_parts)
        stats = SharedStats(args.stats.resolve(), head.stdout.strip(), part)
        print(f"Mutation stats part: {part[0] + 1} of {part[1]}" if part else f"Mutation stats from {args.stats}")
    print(f"Mutation shard: {args.shard + 1} of {args.shards}")
    report = run_gate(root, changes, args.output.resolve(), args.budget, (args.shard, args.shards), stats, first)
    if (failing := report.get("failing_tests")) and (summary := os.environ.get("GITHUB_STEP_SUMMARY")):
        with Path(summary).open("a") as stream:
            stream.write("### Mutation clean baseline failed\n\n" + "".join(f"- `{test}`\n" for test in failing))
    return int(report["failed"])


if __name__ == "__main__":
    raise SystemExit(main())
