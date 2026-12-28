"""Split a focused tests proof into legs by recorded durations, and grade the legs' case records as one verdict."""

import ast
import json
import math
import os
import shlex
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path

from scripts.ci_mutation.browser import has_docker_mark, PurePosixPath
from typing import Any

from scripts.ci_proof_outcome import COMPLETED, RECORD

DURATIONS = ".test_durations"
LEG_SECONDS = 300.0
MAX_LEGS = 6
UNKNOWN_SECONDS = 10.0
BROKE = ("failed", "error", "errors")
RAN = ("passed", "skipped", "xfailed", "xpassed", *BROKE)


def covers(path: str, node: str) -> bool:
    """Whether a requested path, directory or node id selects this node id or path."""
    return node == path or node.startswith((f"{path}::", f"{path}[", f"{path}/"))


def normalized(path: str) -> str:
    """A requested path with its file part in the normal form recorded node ids use and its node part unchanged."""
    file, sep, node = path.partition("::")
    return str(PurePosixPath(file)) + sep + node


def plan(requested: Sequence[str], durations: Mapping[str, float]) -> list[list[str]]:
    """Split requested paths into at most MAX_LEGS legs of about LEG_SECONDS recorded seconds each. A file, its node
    ids and every path under a requested directory share one leg, each leg keeps the request order, and a group
    without a recorded duration weighs UNKNOWN_SECONDS. The heaviest group goes first to the lightest leg. Paths
    compare in normal form, so tests/swarm/ and tests/./swarm select what tests/swarm selects."""
    names = {path: normalized(path) for path in requested}
    files = {path: name.split("::")[0] for path, name in names.items()}
    home = {path: min(name for name in files.values() if covers(name, file)) for path, file in files.items()}
    groups: dict[str, list[str]] = {}
    for path in requested:
        groups.setdefault(home[path], []).append(names[path])
    weights = {
        name: sum(seconds for node, seconds in durations.items() if any(covers(path, node) for path in group))
        or UNKNOWN_SECONDS
        for name, group in groups.items()
    }
    count = min(MAX_LEGS, len(weights), max(1, math.ceil(sum(weights.values()) / LEG_SECONDS)))
    legs: list[list[str]] = [[] for _ in range(count)]
    for name in sorted(weights, key=lambda name: (-weights[name], name)):
        min(legs, key=lambda leg: sum(weights[group] for group in leg)).append(name)
    return [[path for path in requested if home[path] in leg] for leg in legs]


def leg_problems(leg: Mapping[str, Any], record: Mapping[str, Any] | None) -> list[str]:
    """Why one leg's case record does not prove the leg ran its planned paths and every case it collected."""
    number = leg["leg"]
    if record is None:
        return [f"leg {number} left no case record"]
    counts: Mapping[str, int] = record["counts"]
    problems: list[str] = []
    if record["paths"] != leg["paths"].split():
        problems.append(f"leg {number} ran {' '.join(record['paths'])} instead of its planned {leg['paths']}")
    if broke := sum(counts.get(name, 0) for name in BROKE):
        problems.append(f"leg {number} has {broke} failed or errored cases")
    ran = sum(counts.get(name, 0) for name in RAN)
    if not record["items"]:
        problems.append(f"leg {number} names no collected case")
    elif ran < record["items"]:
        problems.append(f"leg {number} reached an outcome for {ran} of the {record['items']} cases it collected")
    return problems


def verdict(
    legs: Sequence[Mapping[str, Any]], requested: Sequence[str], records: Mapping[int, Mapping[str, Any]], result: str
) -> list[str]:
    """Why the legs do not prove every requested case ran and at least one completed; empty when they prove it."""
    problems = [] if result == "success" else [f"the leg jobs ended {result}"]
    if sorted(path for leg in legs for path in leg["paths"].split()) != sorted(requested):
        problems.append("the legs do not hold every requested path exactly once")
    for leg in legs:
        problems += leg_problems(leg, records.get(leg["leg"]))
    if not sum(found["counts"].get(name, 0) for found in records.values() for name in COMPLETED):
        problems.append("no leg completed a selected test")
    return problems


def outcomes(counts: Mapping[str, int]) -> str:
    """Outcome counts as count and name pairs in name order."""
    return ", ".join(f"{count} {name}" for name, count in sorted(counts.items()))


def write_plan(environ: Mapping[str, str]) -> None:
    """Write the leg matrix and the requested paths as job outputs, and print each leg."""
    requested = environ["TEST_PATHS"].split()
    legs = plan(requested, json.loads(Path(DURATIONS).read_text()))
    include = [{"leg": number, "paths": " ".join(leg)} for number, leg in enumerate(legs, 1)]
    for entry in include:
        print(f"leg {entry['leg']}: {entry['paths']}")
    with Path(environ["GITHUB_OUTPUT"]).open("a") as output:
        output.write(f"matrix={json.dumps({'include': include})}\npaths={' '.join(requested)}\n")


def newest(reports: Path) -> dict[int, Mapping[str, Any]]:
    """The case record of each leg's newest attempt; a rerun of the failed legs leaves the older ones beside it."""
    found = [json.loads(path.read_text()) for path in reports.rglob(RECORD.format("*"))]
    return {record["leg"]: record for record in sorted(found, key=lambda record: record["attempt"])}


def grade(reports: Path, environ: Mapping[str, str]) -> int:
    """Print each leg's cases and their total, and fail unless the plan and the legs prove every requested case ran."""
    if environ["PLAN_RESULT"] != "success":
        print(f"::error title=Focused proof legs::the plan job ended {environ['PLAN_RESULT']}")
        return 1
    records = newest(reports)
    total: Counter[str] = Counter()
    for number, found in sorted(records.items()):
        total.update(found["counts"])
        print(f"leg {number}: {len(found['paths'])} paths, {found['items']} collected, {outcomes(found['counts'])}")
    collected = sum(found["items"] or 0 for found in records.values())
    print(f"{len(records)} legs collected {collected} cases: {outcomes(total)}")
    problems = verdict(
        json.loads(environ["MATRIX"])["include"], environ["REQUESTED"].split(), records, environ["LEGS_RESULT"]
    )
    for problem in problems:
        print(f"::error title=Focused proof legs::{problem}")
    return 1 if problems else 0


def marked_selection(tree: ast.Module, selectors: list[str]) -> bool:
    node: ast.AST = tree
    marked = has_docker_mark(node)
    for selector in selectors:
        name = selector.partition("[")[0]
        selected = next((child for child in ast.iter_child_nodes(node) if getattr(child, "name", None) == name), None)
        if selected is None:
            return False
        node = selected
        marked = marked or has_docker_mark(node)
    return marked or any(has_docker_mark(child) for child in ast.walk(node))


def docker_tests(root: Path, requested: Sequence[str]) -> list[str]:
    docker: list[str] = []
    for selection in requested:
        file, *selectors = selection.split("::")
        path = root / file
        files = sorted(path.rglob("test_*.py")) if path.is_dir() else [path]
        for test in files:
            if marked_selection(ast.parse(test.read_text()), selectors):
                name = test.relative_to(root).as_posix() if path.is_dir() else selection
                if name not in docker:
                    docker.append(name)
    return docker


def refuse_docker(environ: Mapping[str, str]) -> int:
    docker = docker_tests(Path.cwd(), environ["TEST_PATHS"].split())
    if not docker:
        return 0
    for test in docker:
        print(f"::error::{test} needs Docker; use proof=tests-docker.")
    print(
        shlex.join(
            [
                "gh",
                "workflow",
                "run",
                "proofs.yml",
                "--ref",
                environ.get("GITHUB_REF_NAME", "dev"),
                "-f",
                "proof=tests-docker",
                "-f",
                f"tests={' '.join(docker)}",
            ]
        )
    )
    return 1


def main(argv: Sequence[str]) -> int:
    if argv[0] == "docker":
        return refuse_docker(os.environ)
    if argv[0] == "plan":
        if os.environ.get("PROOF_KIND") == "tests" and refuse_docker(os.environ):
            return 1
        write_plan(os.environ)
        return 0
    return grade(Path(argv[1]), os.environ)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
