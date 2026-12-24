"""The mutation summary beside a release: it names the survivors by file and the files not graded."""

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

ROWS = 4000


def describe(report: Mapping[str, Any]) -> str:
    """Return the Markdown summary of a merged report: its counts, each survivor by file and each file not graded."""
    files: list[dict[str, Any]] = report["files"]
    left: list[dict[str, str]] = report["not_mutated"]
    open_files = [entry for entry in files if entry["failures"]]
    rows = [
        f"| {entry['path']} | {row['name']} | {row['status']} | {', '.join(map(str, row['lines']))} |"
        for entry in open_files
        for row in entry["failures"]
    ]
    graded = sum(count for entry in files for count in entry["counts"].values())
    lines = [
        "### Mutation, worked off beside the release",
        "",
        f"Mutants graded: {graded}; survivors or unsettled: {len(rows)} in {len(open_files)} files; "
        f"files not graded: {len(left)}",
    ]
    if rows:
        lines += ["", "| File | Mutant | Result | Lines |", "| --- | --- | --- | --- |", *rows[:ROWS]]
    if len(rows) > ROWS:
        lines += ["", f"{len(rows) - ROWS} more are in the uploaded mutation report."]
    if left:
        lines += ["", "| File | State |", "| --- | --- |"]
        lines += [f"| {entry['path']} | not graded, {entry['reason']} |" for entry in left]
    return "\n".join(lines) + "\n"


def summarize(text: str) -> None:
    """Append the text to the job's step summary, where GitHub gives the step one."""
    if path := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(path).open("a") as summary:
            summary.write(text)
