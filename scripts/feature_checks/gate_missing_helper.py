"""Live checks that a gate runs again the test that asked for a missing helper or looked for a missing document once it
appears, and leaves out the test that did neither."""

import json
import tempfile
from pathlib import Path
from typing import Any

from scripts import dep_manifest
from scripts.feature_checks import loaded_modules

ASKED = "tests/test_asked.py::test_takes_the_helper"
OTHER = "tests/test_other.py::test_alone"
HELPER = "tests/kit.py"
DOCUMENT = "profiles/package/enforcements.json"


def _no_coverage() -> dict[str, Any]:
    """A stand in for a missing coverage package that reads what the real one does here: a file with no data."""
    lent = loaded_modules.absent(["coverage"])
    for package in lent.values():
        package.CoverageData.return_value.measured_files.return_value = set[str]()
    return lent


def noticed() -> bool:
    reports: list[dict[str, Any]] = [
        {"test": test, "files": [], "escapes": False, "loaded": [test.split("::")[0]]} for test in (ASKED, OTHER)
    ]
    reports[0]["absent"] = [HELPER]
    with tempfile.TemporaryDirectory() as scratch, loaded_modules.lent(_no_coverage()):
        report = Path(scratch) / "reports.jsonl"
        report.write_text("".join(f"{json.dumps(row)}\n" for row in reports))
        part = dep_manifest.build(Path(scratch) / ".coverage", [report], Path(scratch), "1" * 40, "live")
    record = dep_manifest.unpack(
        json.loads(json.dumps(dep_manifest.pack(dep_manifest.merge([part], "1" * 40, "live"))))
    )
    appeared = dep_manifest.plan(record, [(HELPER, None, "VALUE = 1\n")], "live")["tests"]
    unrelated = dep_manifest.plan(record, [("tests/spare.py", None, "VALUE = 1\n")], "live")["tests"]
    return appeared == [OTHER] and unrelated == [ASKED, OTHER]


def document_noticed() -> bool:
    tests: dict[str, dict[str, Any]] = {test: {"units": [], "files": [], "escapes": False} for test in (ASKED, OTHER)}
    tests[ASKED] |= {"escapes": True, "reasons": [[f"read.failed:{DOCUMENT}", "hooks/config.py", False]]}
    record: dict[str, Any] = {"version": 2, "commit": "1" * 40, "units": [], "tests": tests}
    appeared = dep_manifest.plan(record, [(DOCUMENT, None, None)], "live")["tests"]
    unrelated = dep_manifest.plan(record, [("profiles/spare.json", None, None)], "live")["tests"]
    return appeared == [OTHER] and unrelated == [ASKED, OTHER]


def second_file_noticed() -> bool:
    missing = ("notes/first.json", "notes/second.json")
    reports: list[dict[str, Any]] = [{"test": test, "files": [], "escapes": False} for test in (ASKED, OTHER)]
    marks = [[f"subprocess.Popen:read.failed:{path}", "tests/test_asked.py", False] for path in missing]
    reports[0] |= {"escapes": True, "reasons": marks}
    for report in reports:
        report["loaded"] = [report["test"].split("::")[0]]
    with tempfile.TemporaryDirectory() as scratch, loaded_modules.lent(_no_coverage()):
        lines = Path(scratch) / "reports.jsonl"
        lines.write_text("".join(f"{json.dumps(row)}\n" for row in reports))
        part = dep_manifest.build(Path(scratch) / ".coverage", [lines], Path(scratch), "1" * 40, "live")
    packed = json.dumps(dep_manifest.pack(dep_manifest.merge([part], "1" * 40, "live")))
    record = dep_manifest.unpack(json.loads(packed))
    left_out = [dep_manifest.plan(record, [(path, None, None)], "live")["tests"] for path in (*missing, "spare.json")]
    return left_out == [[OTHER], [OTHER], [ASKED, OTHER]]
