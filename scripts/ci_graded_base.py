"""Find the newest dev revision a promotion graded green, and whether a dev push starts exactly from it."""

import argparse
import os
import subprocess
from pathlib import Path

from scripts.release_changelog import GRADED


def graded_revision(message: str) -> str:
    """Return the dev revision a promotion commit message names as graded, or an empty string."""
    found = GRADED.search(message)
    return found[1] if found else ""


def skips(graded: str, before: str, queued: bool) -> bool:
    """Whether a merge queue push may skip the pull request gates: only when it starts at the graded revision."""
    return queued and bool(graded) and before == graded


def _git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], capture_output=True, text=True, check=False)


def main(argv: list[str] | None = None) -> int:
    """Write the graded base and the skip decision to the step outputs, failing when no graded revision is found."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--promoted", required=True)
    parser.add_argument("--before", default="")
    parser.add_argument("--actor", default="")
    args = parser.parse_args(argv)
    graded = graded_revision(_git("log", "-1", "--format=%B", args.promoted).stdout)
    if not graded or _git("merge-base", "--is-ancestor", graded, "HEAD").returncode != 0:
        print(f"::error::{args.promoted} names no graded dev revision inside this push's history.")
        return 1
    skip = skips(graded, args.before, args.actor == "github-merge-queue[bot]")
    print(f"Graded dev revision {graded}; the pull request gates {'are skipped' if skip else 'run'}.")
    if output := os.environ.get("GITHUB_OUTPUT"):
        with Path(output).open("a") as stream:
            stream.write(f"base={graded}\ngraded_start={str(skip).lower()}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
