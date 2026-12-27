"""Live check that the installed test planner runs the last tests under one percent without following a changed name,
and still follows names while one percent is left."""

from typing import Any

from scripts import dep_manifest

RECORDED = 200
OPENED = "notes/shared.json"


def _planned(left: int) -> tuple[list[str], int]:
    """The tests left out when a changed file reruns all recorded tests but the given number, and how often the plan
    asked for the readers of changed names, which name the first test."""
    names = [f"tests/test_made.py::test_{number}" for number in range(RECORDED)]
    tests = {
        name: {"units": [], "files": [] if number < left else [OPENED], "escapes": False}
        for number, name in enumerate(names)
    }
    record: dict[str, Any] = {"version": 2, "commit": "1" * 40, "units": [], "tests": tests}
    asked: list[bool] = []

    def readers() -> set[str]:
        asked.append(True)
        return {names[0]}

    return dep_manifest.plan(record, [(OPENED, "1", "2")], "live", readers)["tests"], len(asked)


def holds() -> bool:
    return _planned(1) == ([], 0) and _planned(2) == (["tests/test_made.py::test_1"], 1)
