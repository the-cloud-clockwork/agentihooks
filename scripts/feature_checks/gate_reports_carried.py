"""Live check that the report of a test two gates in a row reuse keeps its files and the commit it was made on, and
that the report of a test that ran again is left out."""

import json
import tempfile
from pathlib import Path
from typing import Any

from scripts import dep_manifest, reused_coverage

FIRST, SECOND = "1" * 40, "2" * 40
REUSED = "tests/test_reused.py::test_reads"
RAN = "tests/test_ran.py::test_runs"
READ = ["docs/read.json"]


def _part(report: dict[str, Any]) -> dict[str, Any]:
    test: dict[str, Any] = {"units": [], "files": report["files"], "escapes": report["escapes"]}
    return {"units": [], "loading": [], "carried": {report["commit"]: [REUSED]}, "tests": {REUSED: test}, "lines": {}}


def carried() -> bool:
    with tempfile.TemporaryDirectory() as scratch:
        first, second, third = (Path(scratch) / name for name in ("first", "second", "third"))
        first.mkdir()
        reports = [{"test": test, "files": READ, "escapes": False} for test in (REUSED, RAN)]
        (first / "reports.jsonl").write_text("".join(f"{json.dumps(report)}\n" for report in reports))
        counts = [
            reused_coverage.keep_reports(first, second, {REUSED}, FIRST),
            reused_coverage.keep_reports(second, third, {REUSED}, SECOND),
        ]
        kept = [json.loads(line) for path in third.rglob("*.jsonl") for line in path.read_text().splitlines()]
    if counts != [1, 1] or kept != [{"commit": FIRST, "test": REUSED, "files": READ, "escapes": False}]:
        return False
    record = dep_manifest.merge([_part(kept[0])], SECOND, "live")
    return record.get("carried") == {FIRST: [REUSED]} and record["tests"][REUSED]["files"] == READ
