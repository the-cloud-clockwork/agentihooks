from typing import Any

from scripts import dep_names


def precise() -> bool:
    one = "tests/test_client.py::test_one|run"
    two = "tests/test_client.py::test_two|run"
    manifest: dict[str, Any] = {
        "units": ["scripts/use.py::lookup", "scripts/catch.py::caller"],
        "loading": [],
        "tests": {one: {"units": [0, 1]}, two: {"units": [0]}},
    }
    caught = "def caller(call):\n    try:\n        return call()\n    except Exception:\n        return None\n"
    new = "class Box:\n    value = 1\n    def key(self, value):\n        return value\n"
    scenarios: list[tuple[str, str, set[str]]] = [
        ("return box.key()", caught, {one}),
        ("return box.key()", "def caller(call):\n    return call()\n", set[str]()),
        ("return hasattr(box, 'key')", caught, {one, two}),
        ("key = 1; return key", caught, set[str]()),
        ("return sorted([], key=str)", caught, set[str]()),
    ]
    for signature in (False, True):
        old = "class Box:\n    value = 1\n"
        if signature:
            old += "    def key(self):\n        return 1\n"
        for reader, handler, expected in scenarios:
            tree = {
                "scripts/box.py": new,
                "scripts/use.py": f"def lookup(box):\n    {reader}\n",
                "scripts/catch.py": handler,
                "tests/test_client.py": "def test_one():\n    pass\n\ndef test_two():\n    pass\n",
            }
            if dep_names.readers(manifest, [("scripts/box.py", old, new)], tree) != expected:
                return False
    return True
