"""Pick the revisions a push to dev is graded against: the short run selects tests from the last green short run, and
the gate, the full Tests run on dev that alone promotes, grades everything since the last promoted revision.

A push that replaced a waiting one leaves the replaced commits ungraded, so neither side starts from the push's own
before commit when an older graded revision is known."""

import argparse
import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

BRANCH = "dev"
SHORT_RUN = "dev-push.yml"
GATE = "test.yml"
PROMOTED = re.compile(r"^Graded dev revision: ([0-9a-f]{40})$", re.MULTILINE)
CANDIDATES = 20
TIMEOUT_S = 60


def _run(*command: str) -> str:
    return subprocess.run(command, capture_output=True, text=True, check=True, timeout=TIMEOUT_S).stdout.strip()


def _api(path: str) -> Any:
    return json.loads(_run("gh", "api", path))


def contains(head: str, commit: str) -> bool:
    """Whether the head's history holds the commit; an unknown commit is not held."""
    found = subprocess.run(["git", "merge-base", "--is-ancestor", commit, head], capture_output=True)
    return found.returncode == 0


def selection_base(repository: str, before: str, head: str) -> str:
    """The newest commit in the head's history whose short run was green, else the commit before the push."""
    query = f"branch={BRANCH}&event=push&status=success&per_page={CANDIDATES}"
    runs = _api(f"repos/{repository}/actions/workflows/{SHORT_RUN}/runs?{query}")["workflow_runs"]
    graded = [str(run["head_sha"]) for run in runs if run["head_sha"] != head]
    return next((commit for commit in [*graded, before] if contains(head, commit)), f"{head}^")


def gate_base(repository: str, head: str) -> str:
    """The dev revision main carries, which must be in the head's history."""
    message = str(_api(f"repos/{repository}/commits/main")["commit"]["message"])
    found = PROMOTED.search(message)
    if not found:
        raise SystemExit("main names no graded dev revision, so the gate has no base to compare with")
    if not contains(head, found[1]):
        raise SystemExit(f"the promoted revision {found[1]} is not in the history of {head}")
    return found[1]


def start(repository: str, head: str) -> str:
    """Start the gate on dev, or say why there is nothing to grade."""
    base = gate_base(repository, head)
    if base == head:
        return f"{head} is already promoted; no gate run is due"
    _run(
        "gh",
        "workflow",
        "run",
        GATE,
        "--repo",
        repository,
        "--ref",
        BRANCH,
        "-f",
        "gate_plant=true",
        "-f",
        f"base={base}",
    )
    return f"Started the gate on {BRANCH} for everything since {base}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("selection-base", "start"))
    parser.add_argument("--repository", default=os.environ.get("GITHUB_REPOSITORY", ""))
    parser.add_argument("--head", required=True)
    parser.add_argument("--before", default="")
    args = parser.parse_args(argv)
    if args.action == "start":
        print(start(args.repository, args.head))
        return 0
    base = selection_base(args.repository, args.before, args.head)
    print(f"Selecting tests for {base}...{args.head}")
    if destination := os.environ.get("GITHUB_OUTPUT"):
        with Path(destination).open("a") as output:
            output.write(f"base={base}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
