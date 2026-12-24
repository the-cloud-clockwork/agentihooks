import argparse
import ast
import json
import os
import subprocess
from pathlib import Path
from time import monotonic
from typing import Any

from scripts.ci_mutation import STARTED
from scripts.ci_mutation.runner import run_gate
from scripts.ci_mutation.scope import blob, discover_changes, is_test_file, named_files
from scripts.ci_mutation.stats import SharedStats
from scripts.ci_mutation.stats_cache import phase


def test_units(source: bytes | None) -> dict[str, str]:
    """Map each collectable test function in a test module to the text of its syntax tree."""
    found: dict[str, str] = {}
    if source is None:
        return found

    def visit(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef) and child.name.startswith("Test"):
                visit(child, f"{prefix}{child.name}::")
            elif isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef) and child.name.startswith("test"):
                found[prefix + child.name] = ast.dump(child)

    visit(ast.parse(source), "")
    return found


def branch_tests(root: Path, base: str, head: str) -> tuple[str, ...]:
    """Name every test function the branch adds or changes since it left base, as pytest node ids.

    A CI checkout leaves old contents on the server. The line counts make git fetch them all at once, where reading
    each file would fetch it alone.
    """
    fork = subprocess.check_output(["git", "merge-base", base, head], cwd=root).decode().strip()
    command = ["git", "diff", "--numstat", "--no-renames", "-z", fork, head, "--", "tests"]
    found: set[str] = set()
    for row in subprocess.check_output(command, cwd=root).decode().split("\0"):
        name = row.rpartition("\t")[2]
        if not is_test_file(name):
            continue
        before = test_units(blob(root, fork, name))
        found.update(
            f"{name}::{unit}" for unit, tree in test_units(blob(root, head, name)).items() if before.get(unit) != tree
        )
    return tuple(sorted(found))


def inline_stats(root: Path) -> bool:
    """Tell whether the plan feeds its only mutation shard from its only stats part."""
    path = root / ".mutation-plan.json"
    if not path.is_file():
        return False
    plan = json.loads(path.read_text())
    return plan.get("shards") == 1 and plan.get("stats_parts") == 1


def incomplete(report: dict[str, Any]) -> bool:
    """Tell whether a file went ungraded or a mutant ended with neither a kill nor a survival."""
    statuses = {row["status"] for file in report["files"] for row in file["failures"]}
    return bool(report["not_mutated"] or statuses - {"survived", "no tests"})


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="origin/dev")
    parser.add_argument("--bases")
    parser.add_argument("--head", default="HEAD")
    parser.add_argument("--paths", nargs="+", help="mutate every line of these files, directories or modules")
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
    if args.stats_part is not None:
        phase("gate startup", STARTED)
    else:
        print(f"Mutation shard startup: {monotonic() - STARTED:.2f} s", flush=True)
    if args.paths is None:
        started = monotonic()
        changes = discover_changes(root, bases, args.head)
        if args.stats_part is not None:
            phase("change discovery", started)
        print(f"Changed Python files: {len(changes)}", flush=True)
    else:
        try:
            changes = named_files(root, args.paths)
        except ValueError as refused:
            parser.error(str(refused))
        print(f"Named Python files: {len(changes)}")
    first = branch_tests(root, bases[0] if isinstance(bases, list) else bases, args.head) if changes else ()
    print(f"Tests new or changed on the branch, run first: {len(first)}")
    stats = None
    if args.stats:
        head = subprocess.run(["git", "rev-parse", args.head], cwd=root, capture_output=True, text=True, check=True)
        part = None if args.stats_part is None else (args.stats_part, args.stats_parts)
        stats = SharedStats(args.stats.resolve(), head.stdout.strip(), part)
        print(f"Mutation stats part: {part[0] + 1} of {part[1]}" if part else f"Mutation stats from {args.stats}")
    print(f"Mutation shard: {args.shard + 1} of {args.shards}")
    output = args.output.resolve()
    shard = (args.shard, args.shards)
    report: dict[str, Any] = run_gate(root, changes, output, args.budget, shard, stats, first)
    if (failing := report.get("failing_tests")) and (summary := os.environ.get("GITHUB_STEP_SUMMARY")):
        with Path(summary).open("a") as stream:
            stream.write("### Mutation clean baseline failed\n\n" + "".join(f"- `{test}`\n" for test in failing))
    return int(report["failed"] if args.paths is None else incomplete(report))


if __name__ == "__main__":
    raise SystemExit(main())
