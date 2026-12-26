"""Live check that the CI lab keeps the test times it measured, asked of the installed store of those times."""

import tempfile
from pathlib import Path

from scripts.ci_lab.measured_times import MeasuredTimes
from scripts.ci_lab.objects import LocalObjects

SLUG = "owner/repository"
TEST = "tests/test_a.py::test_one"


def kept() -> bool:
    """Whether a new scheduler knows the time an earlier one measured, a small swing leaves it and a far one moves
    it."""
    with tempfile.TemporaryDirectory() as folder:
        objects = LocalObjects(Path(folder))
        known: list[float | None] = []
        for seconds in (10.0, 11.0, 40.0):
            times = MeasuredTimes(objects)
            times.note(SLUG, {TEST: seconds})
            times.save(SLUG)
            known.append(MeasuredTimes(objects).of(SLUG).get(TEST))
        return known == [10.0, 10.0, 40.0]
