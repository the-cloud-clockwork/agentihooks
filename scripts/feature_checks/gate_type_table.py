"""Live check that the gate reruns the reader of a changed file type table and reuses that of an unchanged one."""

import hashlib
import tempfile
from pathlib import Path
from typing import Any

from scripts import dep_manifest

READER = "tests/test_types.py::test_reads_the_table"
OTHER = "tests/test_math.py::test_adds"


def followed() -> bool:
    with tempfile.TemporaryDirectory() as folder:
        table = Path(folder) / "mime.types"
        table.write_text("text/x-first first\n")
        entry = f"{table}@{hashlib.sha256(table.read_bytes()).hexdigest()}"
        tests: dict[str, dict[str, Any]] = {
            READER: {"units": [], "files": [entry], "escapes": False},
            OTHER: {"units": [], "files": [], "escapes": False},
        }
        unchanged = dep_manifest.outdated({"tests": tests})
        table.write_text("text/x-second second\n")
        return not unchanged and dep_manifest.outdated({"tests": tests}) == {READER}
