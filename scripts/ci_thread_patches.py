import argparse
import ast
import hashlib
import json
import subprocess
from collections import Counter
from pathlib import Path
from textwrap import dedent
from typing import Any, cast

BASELINE = "tests/registry/THREAD_PATCHES.json"
RULE = ".semgrep-incidents/hive-thread-mock-alive-leaks.yml"


def sites(root: Path, report: dict[str, Any]) -> set[str]:
    found: Counter[str] = Counter()
    for result in report["results"]:
        path = Path(result["path"])
        relative = path.relative_to(root) if path.is_absolute() else path
        source = (root / relative).read_text()
        start, end = result["start"]["line"], result["end"]["line"]
        parents = sorted(
            (
                node
                for node in ast.walk(ast.parse(source))
                if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
                and node.lineno <= start <= (node.end_lineno or node.lineno)
            ),
            key=lambda node: node.lineno,
        )
        name = ".".join(node.name for node in parents)
        statement = dedent("\n".join(source.splitlines()[start - 1 : end]))
        try:
            identity = ast.parse(statement)
        except SyntaxError:
            call = next(
                node
                for node in ast.walk(ast.parse(source))
                if isinstance(node, ast.Call)
                and node.lineno == start
                and node.end_lineno == end
                and node.col_offset + 1 == result["start"]["col"]
            )
            identity = ast.Module(body=[ast.Expr(value=call)], type_ignores=[])
        digest = hashlib.sha256(ast.dump(identity).encode()).hexdigest()
        found[f"{relative.as_posix()}::{name}::{digest}"] += 1
    return {f"{key}::{index}" for key, count in found.items() for index in range(count)}


def check(found: set[str], baseline: set[str], previous: set[str]) -> list[str]:
    problems = [f"new shared Thread patch: {site}" for site in sorted(found - baseline)]
    problems += [f"stale shared Thread suppression: {site}" for site in sorted(baseline - found)]
    problems += [f"shared Thread baseline grew: {site}" for site in sorted(baseline - previous)]
    return problems


def command(rule: str) -> list[str]:
    return [
        "semgrep",
        "scan",
        "--json",
        "--strict",
        "--timeout",
        "30",
        "--metrics",
        "off",
        "--disable-version-check",
        "--x-ignore-semgrepignore-files",
        "--config",
        rule,
        "tests",
    ]


def scan(root: Path, rule: str) -> set[str]:
    result = subprocess.run(
        command(rule),
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    )
    report = json.loads(result.stdout)
    if report.get("errors") or not report.get("paths", {}).get("scanned"):
        raise ValueError(f"Shared Thread scan did not complete: {report.get('errors')}")
    return sites(root, report)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--base", default="origin/dev")
    parser.add_argument("--rule", action="append")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    found = set[str]().union(*(scan(args.root, rule) for rule in args.rule or [RULE]))
    if args.report:
        args.report.write_text(
            json.dumps(
                {
                    site: "Existing fixture shared Thread patch; preserve its current behavior."
                    for site in sorted(found)
                },
                indent=2,
            )
            + "\n"
        )
    path = args.root / BASELINE
    baseline = json.loads(path.read_text())
    if not isinstance(baseline, dict) or any(
        not isinstance(reason, str) or not reason.strip() for reason in cast(dict[str, object], baseline).values()
    ):
        raise ValueError("Every shared Thread suppression requires a review reason")
    baseline = cast(dict[str, str], baseline)
    subprocess.run(
        ["git", "rev-parse", "--verify", f"{args.base}^{{commit}}"], cwd=args.root, capture_output=True, check=True
    )
    previous_blob = subprocess.run(
        ["git", "show", f"{args.base}:{BASELINE}"],
        cwd=args.root,
        capture_output=True,
        text=True,
    )
    previous = set[str](json.loads(previous_blob.stdout)) if previous_blob.returncode == 0 else set(baseline)
    problems = check(found, set(baseline), previous)
    print(f"Shared Thread patches: {len(found)}, reviewed suppressions: {len(baseline)}, previous: {len(previous)}")
    if problems:
        raise SystemExit("\n".join(problems))


if __name__ == "__main__":
    main()
