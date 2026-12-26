"""Live check that the parts of the test dependency record merge into one record that holds the tests of every part, and
that a missing part leaves no record, asked of the installed merge command over two made up parts."""

import json
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

PARTS = ("one", "two")


def _part(name: str) -> dict[str, Any]:
    """The part of a shard that ran one test of its own."""
    return {
        "version": 2,
        "commit": "probe",
        "environment": "probe",
        "units": [f"hooks/{name}.py::run"],
        "loading": [],
        "tests": {f"tests/test_{name}.py::test_run": {"units": [0], "files": [f"{name}.txt"], "escapes": False}},
        "lines": {},
    }


def _merged(*names: str) -> tuple[int, dict[str, Any] | None]:
    """The exit code of a merge that needs every part but finds only the named ones, and the record it wrote."""
    from scripts import dep_manifest

    with TemporaryDirectory() as folder:
        parts, out = Path(folder, "parts"), Path(folder, "record.json")
        parts.mkdir()
        for name in names:
            (parts / f"{name}.json").write_text(json.dumps(dep_manifest.pack(_part(name))))
        argv = ["merge", "--parts", str(parts), "--least", str(len(PARTS)), "--commit", "probe"]
        argv += ["--environment", "probe", "--out", str(out), "--packed", str(Path(folder, "packed.json"))]
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            code = dep_manifest.main(argv)
        return code, json.loads(out.read_text()) if out.exists() else None


def whole_or_none() -> bool:
    """Whether every part together makes a record with the test, unit and file of each, and one part alone none."""
    code, record = _merged(*PARTS)
    if code or record is None:
        return False
    held = {
        test: ([record["units"][unit] for unit in found["units"]], found["files"])
        for test, found in record["tests"].items()
    }
    wanted = {f"tests/test_{name}.py::test_run": ([f"hooks/{name}.py::run"], [f"{name}.txt"]) for name in PARTS}
    return held == wanted and all(_merged(name) == (1, None) for name in PARTS)
