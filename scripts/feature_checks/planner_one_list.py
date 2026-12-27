"""Live check that the installed test planner follows every file a changed module is handed to, and an import circle."""

from typing import Any
from unittest.mock import patch

from scripts import dep_names

LIMIT, COUNT = 5, 20
LIMITS = "scripts/limits.py"
CHANGED: list[tuple[str, str | None, str | None]] = [(LIMITS, "LIMIT = 3\n", "LIMIT = 4\n")]
HANDS = "".join(f"box.hand_{index} = limits\n" for index in range(COUNT))
HELD = {
    LIMITS: "LIMIT = 4\n",
    "scripts/box.py": f"from scripts import limits\n\nbox = object()\n{HANDS}",
    **{f"tests/test_{n}.py": f"def test_one(box):\n    assert box.hand_{n}.LIMIT\n" for n in range(COUNT)},
}
CIRCLE = {
    LIMITS: "LIMIT = 4\n",
    "scripts/way.py": "from scripts.limits import LIMIT as VALUE\n",
    "scripts/hub.py": "".join(f"from scripts.{name} import VALUE\n" for name in ("one", "two", "three", "way")),
    **{f"scripts/{name}.py": "from scripts.hub import VALUE\n" for name in ("one", "two", "three")},
}


def _every_hand() -> bool:
    tests: dict[str, Any] = {f"tests/test_{index}.py::test_one": {"units": []} for index in range(COUNT)}
    record: dict[str, Any] = {"units": [], "tests": tests}
    with patch.object(dep_names, "HANDS", LIMIT):
        return dep_names.readers(record, CHANGED, HELD) == set(tests)


def _circle() -> bool:
    names = dep_names.Names(CIRCLE, set())
    return all(names.leads(f"scripts.{name}.VALUE", LIMITS) for name in ("hub", "one", "two", "three"))


def holds() -> bool:
    return _every_hand() and _circle()
