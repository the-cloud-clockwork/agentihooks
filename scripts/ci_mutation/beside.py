"""The mutation result beside a release: the verdict of the mutation jobs, which nothing may need, and the summary
that names the survivors by file and the files not graded."""

import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

PLAN, STATS, MERGE = "mutation-plan", "mutation-stats", "mutation"
ROWS = 4000


def results(needs: Mapping[str, Any]) -> dict[str, str]:
    """Return how each required mutation job ended, a lab verdict that holds authority taking the job's place."""
    plan, lab = needs[PLAN], needs["lab-verdict"].get("outputs") or {}
    outputs = plan.get("outputs") or {}
    ended = {name: str(needs[name]["result"]) for name in (PLAN, STATS, MERGE)}
    collected = "true" in (outputs.get("forwarded"), outputs.get("collected"))
    if ended[PLAN] == "success" and collected and ended[STATS] == "skipped":
        ended[STATS] = "success"
    authority = json.loads(lab.get("authoritative") or "{}")
    return {
        name: lab.get(f"lab_{name}") or result if authority.get(name) is True else result
        for name, result in ended.items()
    }


def outcome(needs: Mapping[str, Any]) -> tuple[bool, str]:
    """Return whether every changed file was graded with no survivor left, and the line that says so or why not."""
    if (lab := needs["lab-verdict"]["result"]) not in ("success", "skipped"):
        return False, f"Not graded: lab-verdict ended {lab}, so no lab result can be read."
    outputs = needs[PLAN].get("outputs") or {}
    inline = outputs.get("shards") == outputs.get("stats_parts") == "[0]"
    ended = results(needs)
    for name in (PLAN, STATS):
        if inline and ended[name] == "failure":
            return False, f"The {name} job ended failure; its log names the survivors and the files not graded."
        if ended[name] != "success":
            return False, f"Not graded: {name} ended {ended[name]}, so no mutant has a result."
    if ended[MERGE] == "failure":
        return False, "The mutation job ended failure; its summary names the survivors and the files not graded."
    if ended[MERGE] != ("skipped" if inline else "success"):
        return False, f"Not graded: {MERGE} ended {ended[MERGE]}, so no mutant has a merged result."
    return True, "Every changed file was graded and no survivor is left."


def describe(report: Mapping[str, Any]) -> str:
    """Return the Markdown summary of a merged report: its counts, each survivor by file and each file not graded."""
    files, left = report["files"], report["not_mutated"]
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


def main() -> int:
    met, text = outcome(json.loads(os.environ["NEEDS"]))
    print(text)
    summarize(text + "\n")
    return int(not met)


if __name__ == "__main__":
    raise SystemExit(main())
