"""Live check that the installed test planner reruns only the recorded readers of an edited Python file outside hooks,
scripts and tests, and every test for such a file no test is recorded to read. It needs no network."""

from typing import Any

from scripts import dep_manifest

READ = "profiles/package/roles/_guards/read.py"
SPARE = "profiles/package/roles/_guards/spare.py"
READER = "tests/test_reader.py::test_one"
OTHER = "tests/test_other.py::test_one"


def _record() -> dict[str, Any]:
    return {
        "version": 2,
        "commit": "c",
        "environment": "e",
        "units": [],
        "imports": {"tests/test_reader.py": [READ], "tests/test_other.py": []},
        "tests": {test: {"units": [], "files": [], "escapes": False} for test in (READER, OTHER)},
    }


def kept() -> bool:
    """Whether an edited file names its one reader and an edited file without a recorded reader names every test."""
    named, spare = (dep_manifest.invalidated(_record(), [(path, "A = 1\n", "A = 2\n")]) for path in (READ, SPARE))
    return named == ({READER}, None) and spare == ({READER, OTHER}, SPARE)
