"""Live check that the CI lab keeps the test times it measured, asked of the installed store of those times."""

import tempfile
from pathlib import Path

SLUG = "owner/repository"
TEST = "tests/test_a.py::test_one"


def kept() -> bool:
    """Whether a new scheduler knows the time an earlier one measured, a small swing leaves it and a far one moves
    it."""
    from scripts.ci_lab.measured_times import MeasuredTimes
    from scripts.ci_lab.objects import LocalObjects

    with tempfile.TemporaryDirectory() as folder:
        objects = LocalObjects(Path(folder))
        known: list[float | None] = []
        for seconds in (10.0, 11.0, 40.0):
            times = MeasuredTimes(objects)
            times.note(SLUG, {TEST: seconds})
            times.save(SLUG)
            known.append(MeasuredTimes(objects).of(SLUG).get(TEST))
        return known == [10.0, 10.0, 40.0]


def readable() -> bool:
    """Whether the copy a grade names still gives the time it was cut with after the time moved and was saved."""
    from scripts.ci_lab.measured_times import MeasuredTimes, copied
    from scripts.ci_lab.objects import LocalObjects

    with tempfile.TemporaryDirectory() as folder:
        objects = LocalObjects(Path(folder))
        times = MeasuredTimes(objects)
        found: list[tuple[str, float]] = []
        for seconds in (10.0, 40.0):
            times.note(SLUG, {TEST: seconds})
            found.append((times.cut(SLUG).copy, seconds))
            times.save(SLUG)
        return all(copied(objects, path).seconds.get(TEST) == seconds for path, seconds in found)
