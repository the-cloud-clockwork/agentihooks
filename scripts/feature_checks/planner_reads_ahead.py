"""Live check that the installed test planner reads a tree in processes beside it and names the same tests as alone."""

from typing import Any
from unittest.mock import patch

from scripts import dep_ahead, dep_names

PROCESSES = 2
WAIT = 60
OLD, NEW = "LIMIT = 3\nOTHER = 4\n", "LIMIT = 30\nOTHER = 4\n"
TREE = {
    "scripts/limits.py": NEW,
    "scripts/derived.py": "from scripts.limits import LIMIT\n\nDOUBLE = LIMIT * 2\n",
    "tests/test_far.py": "from scripts.derived import DOUBLE\n\n\ndef test_far():\n    assert DOUBLE\n",
    "tests/test_other.py": "from scripts.limits import OTHER\n\n\ndef test_other():\n    assert OTHER\n",
}
FAR, OTHER = "tests/test_far.py::test_far", "tests/test_other.py::test_other"
CHANGED: list[tuple[str, str | None, str | None]] = [("scripts/limits.py", OLD, NEW)]


def holds() -> bool:
    record: dict[str, Any] = {"units": [], "tests": {test: {"units": []} for test in (FAR, OTHER)}}
    reading = dep_names.Reading(TREE)
    try:
        with patch.object(dep_ahead, "processes", lambda: PROCESSES):
            reading.begin()
        for future, _ in list(reading.ahead.shares.values()):
            future.result(timeout=WAIT)
        beside = dep_names.readers(record, CHANGED, TREE, reading)
    finally:
        reading.close()
    return beside == dep_names.readers(record, CHANGED, TREE) == {FAR} and bool(reading.modules) and not reading.alone
