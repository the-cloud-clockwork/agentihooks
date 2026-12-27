from typing import Any

import pytest

from scripts import dep_names


def _readers(reader: str, caught: str = "", *, signature: bool = False) -> set[str]:
    old = "class Box:\n    pass\n"
    if signature:
        old = "class Box:\n    def key(self):\n        return 1\n"
    new = "class Box:\n    def key(self, value):\n        return value\n"
    tree = {
        "scripts/box.py": new,
        "scripts/use.py": f"def lookup(box):\n    {reader}\n",
        "scripts/catch.py": caught or "def caller(call):\n    return call()\n",
        "tests/test_client.py": "def test_one():\n    pass\n\ndef test_two():\n    pass\n",
    }
    manifest: dict[str, Any] = {
        "units": ["scripts/use.py::lookup", "scripts/catch.py::caller"],
        "loading": [],
        "tests": {
            "tests/test_client.py::test_one|run": {"units": [0, 1]},
            "tests/test_client.py::test_two|run": {"units": [0]},
        },
    }
    return dep_names.readers(manifest, [("scripts/box.py", old, new)], tree)


@pytest.mark.feature("gate-follows-changed-names")
@pytest.mark.parametrize("signature", [False, True])
def test_a_method_lookup_without_a_caught_error_keeps_passed_tests(signature: bool) -> None:
    assert _readers("return box.key()", signature=signature) == set()


@pytest.mark.feature("gate-follows-changed-names")
@pytest.mark.parametrize("signature", [False, True])
@pytest.mark.parametrize(
    "error", ["", "Exception", "BaseException", "AttributeError", "TypeError", "(ValueError, TypeError)"]
)
def test_a_catch_in_any_executed_function_keeps_the_method_reader(error: str, signature: bool) -> None:
    caught = f"def caller(call):\n    try:\n        return call()\n    except {error}:\n        return None\n"
    assert _readers("return box.key()", caught, signature=signature) == {"tests/test_client.py::test_one|run"}


@pytest.mark.feature("gate-follows-changed-names")
def test_an_unrelated_error_handler_does_not_make_a_method_lookup_reachable() -> None:
    caught = "def caller(call):\n    try:\n        return call()\n    except ValueError:\n        return None\n"
    assert _readers("return box.key()", caught) == set()


@pytest.mark.feature("gate-follows-changed-names")
@pytest.mark.parametrize(
    "reader", ["key = 1; return key", "return sorted([], key=str)", "return hasattr(box, 'other')"]
)
def test_a_plain_local_or_keyword_named_key_does_not_lookup_a_method(reader: str) -> None:
    caught = "def caller(call):\n    try:\n        return call()\n    except Exception:\n        return None\n"
    assert _readers(reader, caught) == set()


@pytest.mark.feature("gate-follows-changed-names")
@pytest.mark.parametrize(
    "reader",
    [
        "return hasattr(box, 'key')",
        "return getattr(box, 'key', None)",
        "return vars(box)",
        "return dir(box)",
        "return box.__dict__",
    ],
)
def test_class_inspection_keeps_the_tests_that_executed_it(reader: str) -> None:
    assert _readers(reader) == {"tests/test_client.py::test_one|run", "tests/test_client.py::test_two|run"}
