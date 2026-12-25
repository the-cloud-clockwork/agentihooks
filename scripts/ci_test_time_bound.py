"""Fail when a test in the cpu.jsonl of a unit leg came close to its own time limit; --report only warns."""

import argparse
import json
from pathlib import Path

SHARE = 0.9


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("records", type=Path)
    parser.add_argument("--report", action="store_true")
    args = parser.parse_args(argv)
    records: Path = args.records
    report: bool = args.report
    lines = records.read_text().splitlines() if records.is_file() else []
    if not lines:
        print(f"::error::No test times at {records}, so no test can be graded.")
        return 1
    rows = [json.loads(line) for line in lines]
    close = [row for row in rows if row["limit"] and row["seconds"] > SHARE * row["limit"]]
    level = "warning" if report else "error"
    for row in close:
        took = f"{row['nodeid']} took {row['seconds']:.1f} of its {row['limit']:g} seconds"
        print(f"::{level} title=Test close to its limit::{took}")
    return int(bool(close) and not report)


if __name__ == "__main__":
    raise SystemExit(main())
