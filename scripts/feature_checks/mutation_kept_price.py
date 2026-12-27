"""Live check that the installed mutation planner prices a file from the rows an earlier run kept for its path, never
under what the plan of that run charged, and from its tests when no run kept any."""

import json
import re
import zipfile
from contextlib import redirect_stdout
from importlib import import_module
from importlib.util import find_spec
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import Mock, patch

from scripts.feature_checks import loaded_modules
from scripts.feature_checks.mutation_traces_reaching import TEST_ONLY

SOURCE = "scripts/core.py"
TESTS = "tests/test_core.py"
MUTANTS = 4
TEST_SECONDS = 8.0
PRICED = re.compile(r"mutants priced at (\d+) seconds")


def _record(figures: dict[str, float]) -> bytes:
    """Pack the kept results of an earlier run, whose rows hold these figures, under a key the file has no more."""
    graded: dict[str, Any] = {
        "name": "scripts.core.x_near__mutmut_1",
        "status": "killed",
        "lines": [],
        "fingerprint": "",
    }
    row = {**graded, **figures}
    packed = BytesIO()
    with zipfile.ZipFile(packed, "w") as archive:
        archive.writestr("kept.json", json.dumps({"earlier key": {"path": SOURCE, "rows": [row]}}))
    return packed.getvalue()


def _price(figures: dict[str, float]) -> int:
    """Return the seconds the planner prices the file at beside an earlier run with these figures."""
    plan, kept = import_module("scripts.ci_mutation.plan"), import_module("scripts.ci_mutation.kept")
    said = StringIO()
    with (
        TemporaryDirectory() as made,
        redirect_stdout(said),
        patch.object(kept, "records", return_value=iter([_record(figures)])),
        patch.object(kept, "keys", return_value={SOURCE: "key of now"}),
        patch.object(plan, "graded_mutants", return_value=MUTANTS),
        patch.object(plan, "file_seconds", return_value={TESTS: TEST_SECONDS}),
    ):
        (Path(made) / SOURCE).parent.mkdir()
        (Path(made) / SOURCE).write_text("def near(value):\n    return value + 1\n")
        plan.plan_rest(Path(made), "o/r", {SOURCE: {2}}, {SOURCE: [TESTS]}, {SOURCE: [TESTS]}, {})
    found = PRICED.search(said.getvalue())
    return int(found[1]) if found else -1


def priced() -> bool:
    """Whether four mutants cost their tests without earlier figures, the measured seconds with them, and the charge
    of the earlier plan when that is higher."""
    missing: dict[str, Any] = (
        {} if find_spec("pytest") and find_spec("mutmut") else {name: Mock() for name in TEST_ONLY}
    )
    with loaded_modules.lent(missing):
        prices = [
            _price(figures) for figures in ({}, {"seconds": 2.0, "planned": 7.0}, {"seconds": 2.0, "planned": 10.0})
        ]
    return prices == [62, 32, 40]
