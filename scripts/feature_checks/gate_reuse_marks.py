"""Live check that a changed constant reruns the test that reads it and leaves the last pass of an unrelated one valid."""

from typing import Any

from scripts import dep_manifest, dep_names

LIMITS = "scripts/limits.py"
READER = "tests/test_limit.py::test_reads_the_limit"
OTHER = "tests/test_math.py::test_adds"
TREE = {
    LIMITS: "LIMIT = 4\n",
    "tests/test_limit.py": "from scripts.limits import LIMIT\n\n\ndef test_reads_the_limit():\n    assert LIMIT\n",
    "tests/test_math.py": "import importlib\n\n\ndef test_adds():\n    assert 1 + 1 == 2\n",
}


def precise() -> bool:
    tests: dict[str, dict[str, Any]] = {test: {"units": [], "files": [], "escapes": False} for test in (READER, OTHER)}
    record: dict[str, Any] = {"version": 2, "commit": "0" * 40, "units": [], "loading": [], "tests": tests}
    changed: list[tuple[str, str | None, str | None]] = [(LIMITS, "LIMIT = 3\n", TREE[LIMITS])]
    planned = dep_manifest.plan(record, changed, "1", lambda: dep_names.readers(record, changed, TREE))
    return planned["tests"] == [OTHER]
