"""Live check that a gate runs again the test that asked for a helper which was missing once the helper appears, and
leaves out the test that asked for none."""

import json
import tempfile
from pathlib import Path
from typing import Any

from scripts import dep_manifest

ASKED = "tests/test_asked.py::test_takes_the_helper"
OTHER = "tests/test_other.py::test_alone"
HELPER = "tests/kit.py"


def noticed() -> bool:
    reports: list[dict[str, Any]] = [
        {"test": test, "files": [], "escapes": False, "loaded": [test.split("::")[0]]} for test in (ASKED, OTHER)
    ]
    reports[0]["absent"] = [HELPER]
    with tempfile.TemporaryDirectory() as scratch:
        report = Path(scratch) / "reports.jsonl"
        report.write_text("".join(f"{json.dumps(row)}\n" for row in reports))
        part = dep_manifest.build(Path(scratch) / ".coverage", [report], Path(scratch), "1" * 40, "live")
    record = dep_manifest.unpack(
        json.loads(json.dumps(dep_manifest.pack(dep_manifest.merge([part], "1" * 40, "live"))))
    )
    appeared = dep_manifest.plan(record, [(HELPER, None, "VALUE = 1\n")], "live")["tests"]
    unrelated = dep_manifest.plan(record, [("tests/spare.py", None, "VALUE = 1\n")], "live")["tests"]
    return appeared == [OTHER] and unrelated == [ASKED, OTHER]
