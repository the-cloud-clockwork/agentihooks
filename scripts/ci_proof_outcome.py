import json
import os
import re
import sys
from pathlib import Path

COMPLETED = ("passed", "failed", "xfailed", "xpassed")
ANSI = re.compile(r"\x1b\[[0-9;]*m")
INTERNAL = re.compile(r"^(?:\[gw\d+\] )?INTERNALERROR>", re.M)
COLLECTED = re.compile(r"\b\d+ workers? \[(\d+) items?\]")
RECORD = "focused-leg-{}.json"


def summary(line: str) -> str | None:
    line = line.strip()
    head, found, tail = line.strip("= ").rpartition(" in ")
    return head if found and line[:1] == line[-1:] == "=" and tail[:1].isdigit() else None


def counts(log: str) -> dict[str, int]:
    """Outcome counts of the last pytest summary line of a log without colour codes."""
    summaries = [found for line in log.splitlines() if (found := summary(line))]
    parts = [part.partition(" ") for part in summaries[-1].split(", ")] if summaries else []
    return {name: int(n) for n, _, name in parts if n.isdigit()}


def verdict(log: str, reached: tuple[str, ...] = COMPLETED) -> str | None:
    log = ANSI.sub("", log)
    if INTERNAL.search(log):
        return "pytest raised an internal error."
    if not sum(counts(log).get(name, 0) for name in reached):
        return "No selected test completed."
    return None


def record(log: str, leg: str, paths: str, attempt: str) -> dict[str, object]:
    """The case record of one focused proof leg: the run attempt, its paths, the items pytest collected and the
    outcome counts."""
    log = ANSI.sub("", log)
    found = COLLECTED.search(log)
    items = int(found[1]) if found else None
    return {"leg": int(leg), "attempt": int(attempt), "paths": paths.split(), "items": items, "counts": counts(log)}


def main(argv: list[str]) -> int:
    log = Path(argv[0]).read_text(errors="replace")
    if leg := os.environ.get("TEST_LEG"):
        reports = Path(os.environ["PROOF_REPORT_DIR"])
        reports.mkdir(parents=True, exist_ok=True)
        found = record(log, leg, os.environ["TEST_PATHS"], os.environ["GITHUB_RUN_ATTEMPT"])
        (reports / RECORD.format(leg)).write_text(json.dumps(found))
    reason = verdict(log, (*COMPLETED, "skipped") if leg else COMPLETED)
    if reason:
        print(f"::error title=Focused proof::{reason}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
