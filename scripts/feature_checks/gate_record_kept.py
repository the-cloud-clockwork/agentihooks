"""Live check that a changed CODEOWNERS file reruns its reader alone, while a file the unit jobs install from still
voids the whole record of the last gate, and that of the jobs of the Tests workflow only one that prepares or runs
tests voids it."""

import json

from scripts import dep_manifest

OWNERS = ".github/CODEOWNERS"
LOCK = ".github/test-requirements.lock"
READER = "tests/test_owners.py::test_reads_the_owners"
OTHER = "tests/test_math.py::test_adds"


def _judged(path: str) -> tuple[set[str], str | None]:
    tests: dict[str, dict[str, object]] = {
        READER: {"units": [], "files": [OWNERS], "escapes": False},
        OTHER: {"units": [], "files": [], "escapes": False},
    }
    record: dict[str, object] = {"version": 2, "commit": "0" * 40, "units": [], "tests": tests}
    return dep_manifest.invalidated(record, dep_manifest.Changes([(path, "before", "after")], frozenset({LOCK})))


def kept() -> bool:
    return _judged(OWNERS) == ({READER}, None) and _judged(LOCK) == ({READER, OTHER}, LOCK)


def _voids(changed: str) -> bool:
    jobs: dict[str, dict[str, object]] = {
        "unit": {"needs": ["split", "select", "admission"]},
        "split": {},
        "select": {},
        "admission": {},
    }
    moved = {**jobs, changed: {**jobs[changed], "steps": [{"run": "changed"}]}}
    return dep_manifest.workflow_execution_changed(json.dumps({"jobs": jobs}), json.dumps({"jobs": moved}))


def kept_past_deciding_jobs() -> bool:
    return not _voids("admission") and all(map(_voids, ("unit", "split", "select")))
