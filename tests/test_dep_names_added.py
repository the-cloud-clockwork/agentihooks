from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from scripts import dep_manifest, dep_names


def _readers(
    reader: str,
    caught: str = "",
    *,
    signature: bool = False,
    imports: str = "",
    old_source: str = "",
    broken: bool = False,
    catch_unit: str = "caller",
) -> set[str]:
    old = old_source or "class Box:\n    value = 1\n"
    if signature:
        old = "class Box:\n    value = 1\n    def key(self):\n        return 1\n"
    new = "class Box:\n    value = 1\n    def key(self, value):\n        return value\n"
    tree = {
        "scripts/box.py": new,
        "scripts/use.py": f"{imports}\ndef lookup(box):\n    {reader}\n",
        "scripts/catch.py": caught or "def caller(call):\n    return call()\n",
        "tests/test_client.py": "def test_one():\n    pass\n\ndef test_two():\n    pass\n",
    }
    manifest: dict[str, Any] = {
        "units": ["scripts/use.py::lookup", f"scripts/catch.py::{catch_unit}"],
        "loading": [],
        "tests": {
            "tests/test_client.py::test_one|run": {"units": [0, 1]},
            "tests/test_client.py::test_two|run": {"units": [0]},
        },
    }
    if broken:
        tree["scripts/broken.py"] = "def incomplete("
        manifest["units"].append("scripts/broken.py::incomplete")
        manifest["tests"]["tests/test_client.py::test_one|run"]["units"].append(2)
    return dep_names.readers(manifest, [("scripts/box.py", old, new)], tree)


@pytest.mark.feature("gate-follows-changed-names")
@pytest.mark.parametrize(
    "reader,imports",
    [
        ("return box.key()", ""),
        ("return find(box, 'key')", "from builtins import getattr as find"),
    ],
)
def test_a_worker_returned_module_supplies_method_context_without_another_read(reader: str, imports: str) -> None:
    read = dep_names.read
    dep_names._method_context.cache_clear()
    dep_names.method_facts.cache_clear()

    def delivered(reading: dep_names.Reading, path: str) -> dep_names.Module:
        return read(reading.tree[path])

    def foreground(source: str) -> dep_names.Module:
        assert "def lookup(box)" not in source and "def caller(call)" not in source
        return read(source)

    caught = "def caller(call):\n    try:\n        return call()\n    except AttributeError:\n        return None\n"
    with patch.object(dep_names.Reading, "module", delivered), patch.object(dep_names, "read", foreground):
        assert _readers(reader, caught, imports=imports) == {"tests/test_client.py::test_one|run"}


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
def test_an_added_method_is_not_looked_up_by_the_timeout_hooks_every_test_runs() -> None:
    hooks = "scripts/ci_leg_evidence.py"
    new = "class Box:\n    value = 1\n    def scanner(self, value):\n        return value\n"
    test = "tests/test_client.py"
    tree = {"scripts/box.py": new, hooks: Path(hooks).read_text(), test: "def test_one():\n    pass\n"}
    names = ("pytest_timeout_set_timer", "pytest_timeout_set_timer.cancel", "pytest_fixture_setup")
    manifest: dict[str, Any] = {
        "units": [f"{hooks}::{name}" for name in names],
        "loading": [],
        "tests": {f"{test}::test_one|run": {"units": [0, 1, 2]}},
    }
    assert dep_names.readers(manifest, [("scripts/box.py", "class Box:\n    value = 1\n", new)], tree) == set()


@pytest.mark.feature("gate-follows-changed-names")
@pytest.mark.parametrize(
    "path", ["targets/codex_target.py", "targets/copilot_target.py", "targets/_common.py", "owned_launches.py"]
)
def test_a_top_level_edit_of_a_target_reaches_no_path_resolver_every_test_runs(path: str) -> None:
    from scripts import owned_launches
    from scripts.targets import _common, codex_target, copilot_target

    resolvers: list[Any] = [
        codex_target.codex_home,
        copilot_target.copilot_home,
        copilot_target.CopilotAdapter._bypass_env_file,
        _common.agents_skills_home,
        _common._install_module,
        owned_launches.state_home,
    ]
    codes = [resolver.__code__ for resolver in resolvers]
    units = [f"{Path(code.co_filename).relative_to(Path.cwd()).as_posix()}::{code.co_qualname}" for code in codes]
    source = Path("scripts", path).read_text()
    assert dep_manifest.affected_units(units, [(f"scripts/{path}", source, f"{source}\nADDED = 1\n")]) == set()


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


@pytest.mark.feature("gate-follows-changed-names")
@pytest.mark.parametrize(
    ("imports", "reader"),
    [
        ("from builtins import getattr as get", "return get(box, 'key', None)"),
        ("get = getattr", "return get(box, 'key', None)"),
        ("from inspect import getattr_static as get", "return get(box, 'key', None)"),
        ("from inspect import getmembers as members", "return members(box)"),
    ],
)
def test_aliased_inspection_keeps_its_executed_tests(imports: str, reader: str) -> None:
    assert _readers(reader, imports=imports) == {
        "tests/test_client.py::test_one|run",
        "tests/test_client.py::test_two|run",
    }


@pytest.mark.feature("gate-follows-changed-names")
@pytest.mark.parametrize(
    "imports", ["from contextlib import suppress as ignore", "from pytest import raises as ignore"]
)
def test_aliased_error_context_in_an_executed_helper_keeps_the_lookup(imports: str) -> None:
    caught = f"{imports}\ndef caller(call):\n    with ignore(AttributeError):\n        return call()\n"
    assert _readers("return box.key()", caught) == {"tests/test_client.py::test_one|run"}


@pytest.mark.feature("gate-follows-changed-names")
def test_a_property_replaced_by_a_method_keeps_descriptor_observers() -> None:
    old = "class Box:\n    value = 1\n    @property\n    def key(self):\n        return 1\n"
    assert _readers("return callable(box.key)", old_source=old) == {
        "tests/test_client.py::test_one|run",
        "tests/test_client.py::test_two|run",
    }


@pytest.mark.feature("gate-follows-changed-names")
def test_a_recorded_file_that_no_longer_parses_keeps_every_test() -> None:
    assert _readers("return box.key()", broken=True) == {
        "tests/test_client.py::test_one|run",
        "tests/test_client.py::test_two|run",
    }


@pytest.mark.feature("gate-follows-changed-names")
def test_a_shadowed_unrelated_error_name_keeps_the_lookup() -> None:
    caught = "ValueError = AttributeError\ndef caller(call):\n    try:\n        return call()\n    except ValueError:\n        return None\n"
    assert _readers("return box.key()", caught) == {"tests/test_client.py::test_one|run"}


@pytest.mark.feature("gate-follows-changed-names")
def test_a_loading_inspector_does_not_stand_for_every_test() -> None:
    old = "class Box:\n    value = 1\n"
    new = old + "    def key(self):\n        return 1\n"
    tree = {
        "scripts/box.py": new,
        "scripts/inspect_it.py": "def inspect_it(value):\n    return vars(value)\n",
        "tests/test_client.py": "def test_one():\n    pass\n",
    }
    manifest: dict[str, Any] = {
        "units": ["scripts/inspect_it.py::inspect_it"],
        "loading": ["scripts/inspect_it.py::inspect_it"],
        "tests": {"tests/test_client.py::test_one|run": {"units": []}},
    }
    assert dep_names.readers(manifest, [("scripts/box.py", old, new)], tree) == set()


@pytest.mark.feature("gate-follows-changed-names")
@pytest.mark.parametrize("called", ["assertRaises", "assertRaisesRegex", "assert_raises"])
def test_error_assertion_helpers_keep_the_method_lookup(called: str) -> None:
    caught = f"def caller(call):\n    return case.{called}(AttributeError, call)\n"
    assert _readers("return box.key()", caught) == {"tests/test_client.py::test_one|run"}


@pytest.mark.feature("gate-follows-changed-names")
def test_a_recorded_context_manager_exit_keeps_the_method_lookup() -> None:
    caught = "class Guard:\n    def __exit__(self, kind, error, traceback):\n        return True\n"
    assert _readers("return box.key()", caught, catch_unit="Guard.__exit__") == {"tests/test_client.py::test_one|run"}


@pytest.mark.feature("gate-follows-changed-names")
def test_a_commented_fixture_header_is_not_a_wildcard_method_lookup() -> None:
    old = "class Box:\n    value = 1\n"
    new = old + "    def key(self):\n        return 1\n"
    tree = {
        "scripts/box.py": new,
        "tests/conftest.py": "import pytest\n@pytest.fixture(autouse=True)\ndef guard():\n    # fixture header\n    yield\ndef local(key):\n    return key\n",
        "tests/test_client.py": "def test_one():\n    pass\n",
    }
    manifest: dict[str, Any] = {
        "units": [],
        "loading": [],
        "tests": {"tests/test_client.py::test_one|run": {"units": []}},
    }
    assert dep_names.readers(manifest, [("scripts/box.py", old, new)], tree) == set()


@pytest.mark.feature("gate-follows-changed-names")
@pytest.mark.parametrize("inspection", ["inspect.signature(call)", "call.__defaults__", "call.__code__.co_varnames"])
def test_method_metadata_in_another_executed_function_keeps_the_lookup(inspection: str) -> None:
    caught = f"import inspect\ndef caller(call):\n    return {inspection}\n"
    assert _readers("return box.key", caught, signature=True) == {"tests/test_client.py::test_one|run"}


@pytest.mark.feature("gate-follows-changed-names")
@pytest.mark.parametrize("kind", ["staticmethod", "classmethod", "async"])
def test_method_kind_changes_keep_the_general_method_rule(kind: str) -> None:
    head = "    async def key(self):" if kind == "async" else f"    @{kind}\n    def key(self):"
    old = f"class Box:\n    value = 1\n{head}\n        return 1\n"
    assert _readers("return type(box.key)", old_source=old) == {
        "tests/test_client.py::test_one|run",
        "tests/test_client.py::test_two|run",
    }
