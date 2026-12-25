"""Name the tests of a unit leg that came close to their own time limit."""

import argparse
import json
from pathlib import Path

SHARE = 0.9


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="fail when a test took more than nine tenths of its own time limit")
    parser.add_argument("records", type=Path, help="the cpu.jsonl of the leg")
    parser.add_argument("--report", action="store_true", help="warn on a test close to its limit instead of failing")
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
