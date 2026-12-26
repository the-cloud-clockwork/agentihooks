"""Live check that the CI lab hashes a source file once per content when it keys the tests of a head, and hashes a
changed one again, asked of the installed planning over a made up tree."""

from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

CHANGED = "scripts/one.py"
TEXT = "def run():\n    return 2\n"
TREE = {
    CHANGED: b"def run():\n    return 1\n",
    "scripts/two.py": b"def walk():\n    return 3\n",
    "tests/test_one.py": b"def test_run():\n    pass\n",
}
MANIFEST: dict[str, Any] = {
    "units": [f"{CHANGED}::run", "scripts/two.py::walk"],
    "loading": [],
    "tests": {"tests/test_one.py::test_run": {"units": [0, 1], "files": [], "escapes": False}},
}


def changed_source_read_again() -> bool:
    """Whether the second head hashes only the file it changed, with the keys a planning that keeps nothing gives."""
    from scripts import dep_manifest
    from scripts.ci_lab import expand_tests, sources

    hashed: list[str] = []
    read = dep_manifest.unit_hashes

    def noted(source: str) -> dict[str, str]:
        """Hash a source and note its text."""
        hashed.append(source)
        return read(source)

    later = {**TREE, CHANGED: TEXT.encode()}
    with TemporaryDirectory() as name, patch.object(dep_manifest, "unit_hashes", noted):
        with sources.kept_in(Path(name)):
            first = expand_tests.fingerprints(MANIFEST, TREE)
            once = len(hashed) == 2
            hashed.clear()
            second = expand_tests.fingerprints(MANIFEST, later)
            again = list(hashed)
        plain = [expand_tests.fingerprints(MANIFEST, tree) for tree in (TREE, later)]
    return once and again == [TEXT] and [first, second] == plain and first != second
