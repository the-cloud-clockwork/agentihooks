"""Live check that the installed deselect step leaves out exactly the tests dev already passed, with no second list for
results of another run."""

import contextlib
import io
import json
import tempfile
from pathlib import Path

from scripts import dep_manifest

PASSED = "tests/test_kept.py::test_passed_on_dev"
OTHER = "tests/test_kept.py::test_changed"


def dev_alone() -> bool:
    with tempfile.TemporaryDirectory() as scratch, contextlib.redirect_stdout(io.StringIO()):
        planned, collected, out = (Path(scratch) / f"{name}.json" for name in ("plan", "collected", "out"))
        planned.write_text(json.dumps({"tests": [PASSED], "runs": ["1"]}))
        collected.write_text(json.dumps([PASSED, OTHER]))
        code = dep_manifest.main(["deselect", "--plan", str(planned), "--collected", str(collected), "--out", str(out)])
        return code == 0 and json.loads(out.read_text()) == {"tests": [PASSED], "files": []}
