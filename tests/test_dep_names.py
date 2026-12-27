"""A changed module level name runs the tests that can see it, though they ran no line of its file."""

import ast
import json
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from scripts import ci_test_plan, dep_manifest, dep_names

LIMITS = "LIMIT = 3\nOTHER = 4\n\n\ndef compute():\n    return 5\n\n\ndef quiet():\n    return 6\n"
TREE = {
    "scripts/limits.py": LIMITS,
    "scripts/derived.py": "from scripts.limits import LIMIT\n\nDOUBLE = LIMIT * 2\nPLAIN = 1\n",
    "scripts/loaded.py": "from scripts import limits\n\nRESULT = limits.compute()\n",
    "scripts/user.py": "from scripts.derived import DOUBLE\n\n\ndef used():\n    return DOUBLE\n",
    "scripts/table.py": "ROWS = []\nREADY = True\n",
    "scripts/fills.py": "from scripts import limits, table\n\ntable.ROWS.append(limits.LIMIT)\n",
    "tests/conftest.py": "import pytest\n",
    "tests/test_direct.py": "from scripts.limits import LIMIT\n\n\ndef test_direct():\n    assert LIMIT == 3\n",
    "tests/test_far.py": "from scripts import user\n\n\ndef test_far():\n    assert user.used() == 6\n",
    "tests/test_loaded.py": "from scripts.loaded import RESULT\n\n\ndef test_loaded():\n    assert RESULT == 5\n",
    "tests/test_table.py": "from scripts.table import ROWS\n\n\ndef test_table():\n    assert ROWS is not None\n",
    "tests/test_every.py": "from scripts import limits\n\n\ndef test_every():\n    assert vars(limits)\n",
    "tests/test_plain.py": "from scripts.derived import PLAIN\n\n\ndef test_plain():\n    assert PLAIN\n",
}
UNITS = ["scripts/limits.py::compute", "scripts/limits.py::quiet", "scripts/user.py::used"]
TESTS = {name: f"tests/test_{name}.py::test_{name}" for name in ("direct", "far", "loaded", "table", "every", "plain")}


def _manifest(**extra: Any) -> dict[str, Any]:
    ran = {"far": [2]}
    tests = {test: {"units": ran.get(name, []), "files": [], "escapes": False} for name, test in TESTS.items()}
    return {"version": 2, "commit": "base", "units": UNITS, "loading": UNITS[:1], "tests": tests, **extra}


def _run(changed: list[tuple[str, str | None, str | None]], manifest: dict[str, Any] | None = None) -> set[str]:
    tree = {**TREE, **{path: new for path, _, new in changed if new is not None}}
    found = dep_names.readers(manifest or _manifest(), changed, tree)
    return {name for name, test in TESTS.items() if test in found}


@pytest.mark.feature("gate-follows-changed-names")
def test_a_changed_constant_runs_its_direct_and_derived_readers_and_reuses_the_rest() -> None:
    """The bare call that fills the table reaches the rows and the limit, and compute only once it is handed limits."""
    change = ("scripts/limits.py", LIMITS, LIMITS.replace("LIMIT = 3", "LIMIT = 30"))
    assert dep_manifest.invalidated(_manifest(), [change]) == (set(), None)
    assert _run([change]) == {"direct", "far", "table", "every"}
    whole = {**TREE, "scripts/limits.py": change[2], "scripts/fills.py": "from scripts import limits, table\n\n"}
    whole["scripts/fills.py"] += "table.ROWS.append((limits, limits.LIMIT))\n"
    assert TESTS["loaded"] in dep_names.readers(_manifest(), [change], whole)


@pytest.mark.feature("gate-follows-changed-names")
def test_a_changed_constant_nobody_names_runs_only_the_code_that_can_read_every_name() -> None:
    assert _run([("scripts/limits.py", LIMITS, LIMITS.replace("OTHER = 4", "OTHER = 40"))]) == {"every"}


@pytest.mark.feature("gate-follows-changed-names")
def test_a_changed_function_counts_for_its_readers_only_when_it_runs_while_modules_load() -> None:
    assert "loaded" in _run([("scripts/limits.py", LIMITS, LIMITS.replace("return 5", "return 50"))])
    assert _run([("scripts/limits.py", LIMITS, LIMITS.replace("return 6", "return 60"))]) == set()


@pytest.mark.feature("gate-follows-changed-names")
def test_a_record_without_the_functions_run_while_loading_counts_every_function() -> None:
    manifest = _manifest()
    del manifest["loading"]
    change = ("scripts/limits.py", LIMITS, LIMITS.replace("return 5", "return 50"))
    assert "loaded" in _run([change], manifest)


@pytest.mark.feature("gate-follows-changed-names")
def test_an_added_name_and_a_new_file_reach_no_test() -> None:
    assert _run([("scripts/limits.py", LIMITS, LIMITS + "\n\nADDED = 1\n")]) == set()
    assert _run([("scripts/new.py", None, "LIMIT = 1\n")]) == set()


@pytest.mark.feature("gate-follows-changed-names")
def test_a_removed_name_reaches_its_readers() -> None:
    assert {"direct", "far"} <= _run([("scripts/limits.py", LIMITS, LIMITS.replace("LIMIT = 3\n", ""))])


@pytest.mark.feature("gate-follows-changed-names")
def test_a_changed_bare_call_touches_every_name_of_the_module_it_names() -> None:
    old = TREE["scripts/fills.py"]
    assert "table" in _run([("scripts/fills.py", old, old.replace("limits.LIMIT", "7"))])


@pytest.mark.feature("gate-follows-changed-names")
@pytest.mark.parametrize(
    ("call", "used"),
    [
        ("keep('fill the table', limits.LIMIT)", False),
        ("keep(table, limits.LIMIT)", True),
        ("keep('table', limits.LIMIT)", True),
        ("keep('scripts/table.py is filled', limits.LIMIT)", True),
        ("keep('scripts.table is filled', limits.LIMIT)", True),
    ],
    ids=["prose", "name", "one-word", "path", "dotted"],
)
def test_a_bare_call_touches_a_module_its_code_names_and_not_a_word_of_its_prose(call: str, used: bool) -> None:
    fills = f"from scripts import limits, table\nfrom scripts.keeper import keep\n\n{call}\n"
    tree = {**TREE, "scripts/keeper.py": "def keep(*given):\n    return given\n", "scripts/fills.py": fills}
    change = ("scripts/limits.py", LIMITS, LIMITS.replace("LIMIT = 3", "LIMIT = 30"))
    assert (TESTS["table"] in dep_names.readers(_manifest(), [change], tree)) is used


@pytest.mark.feature("gate-follows-changed-names")
@pytest.mark.parametrize(
    ("lines", "used"),
    [
        ("from importlib import import_module\nfar = import_module('scripts.derived')\nkeep('table', LIMIT)", False),
        ("from importlib import import_module\nfar = import_module('scripts.table')\nkeep(far, 'table', LIMIT)", True),
        ("from importlib import import_module\nfar = import_module(NAME)\nkeep(far, 'table', LIMIT)", True),
        ("import importlib\nload = importlib.import_module\nkeep(load, 'table', LIMIT)", True),
        ("from importlib import import_module\nfar = import_module('.table', 'scripts')\nkeep('table', LIMIT)", True),
        ("table = 1\nkeep(table, LIMIT, 'scripts.derived')", False),
        ("from scripts import far\ntable = far.table\nkeep(table, LIMIT)\nimport scripts.table", True),
        ("from importlib import import_module\ntable = import_module(NAME)\nkeep(table, LIMIT)", True),
        ("from importlib import import_module\nfar = import_module(NAME)\nkeep('other.table', LIMIT)", False),
        ("from importlib import import_module\nfar = import_module(NAME)\nkeep('scripts.table', LIMIT)", True),
    ],
    ids=["other", "written", "built", "handed", "relative", "own", "own-held", "own-built", "other-folder", "folder"],
)
def test_a_module_loaded_by_a_written_name_stands_for_that_module_alone(lines: str, used: bool) -> None:
    fills = f"from scripts.limits import LIMIT\nfrom scripts.keeper import keep\n{lines}\n"
    tree = {**TREE, "scripts/keeper.py": "def keep(*given):\n    return given\n", "scripts/fills.py": fills}
    change = ("scripts/limits.py", LIMITS, LIMITS.replace("LIMIT = 3", "LIMIT = 30"))
    assert (TESTS["table"] in dep_names.readers(_manifest(), [change], tree)) is used


KEPT = (
    "import os\n\nROWS = []\nAPART = [os]\n\n\ndef add(row):\n    _put(row)\n\n\ndef _put(row):\n    ROWS.append(row)\n"
    "\n\ndef spare(name, value):\n    globals()[name] = value\n"
)


@pytest.mark.feature("gate-follows-changed-names")
@pytest.mark.parametrize(
    ("call", "name", "used"),
    [
        ("kept.add(LIMIT)", "ROWS", True),
        ("kept.add(LIMIT)", "APART", False),
        ("kept.add(LIMIT)", "os", False),
        ("kept.ROWS.append(LIMIT)", "ROWS", True),
        ("kept.ROWS.append(LIMIT)", "APART", False),
        ("kept.spare('APART', LIMIT)", "APART", True),
        ("fill(kept, LIMIT)", "APART", True),
        ("setattr(kept, 'APART', LIMIT)", "APART", True),
        ("vars(kept).update(APART=LIMIT)", "APART", True),
        ("put(LIMIT)", "ROWS", True),
        ("put(LIMIT)", "APART", False),
    ],
)
def test_a_bare_call_changes_the_names_it_reaches_in_a_module_and_all_of_one_it_hands_on(
    call: str, name: str, used: bool
) -> None:
    head = "from scripts import kept\nfrom scripts.kept import add as put\nfrom scripts.keeper import fill\n"
    tree = {
        "scripts/limits.py": LIMITS,
        "scripts/kept.py": KEPT,
        "scripts/keeper.py": "def fill(*given):\n    return given\n",
        "scripts/fills.py": f"{head}from scripts.limits import LIMIT\n\n{call}\n",
        "tests/test_table.py": f"from scripts import kept\n\n\ndef test_table():\n    assert kept.{name}\n",
    }
    change = ("scripts/limits.py", LIMITS, LIMITS.replace("LIMIT = 3", "LIMIT = 30"))
    assert (TESTS["table"] in dep_names.readers(_manifest(), [change], tree)) is used


@pytest.mark.feature("gate-follows-changed-names")
def test_a_changed_method_body_or_base_counts_as_before() -> None:
    old, reader = BOX.replace("Box:", "Box(Base):"), TREE["tests/test_direct.py"].replace("limits", "box")
    tree = {"scripts/box.py": BOX, "tests/test_direct.py": reader}
    ran = {TESTS["direct"]: {"units": [0], "files": [], "escapes": False}}
    manifest = _manifest(units=["scripts/box.py::Box.grow"], loading=[], tests=ran)
    body = ("scripts/box.py", BOX, BOX.replace("return by", "return by + 1"))
    assert dep_manifest.invalidated(manifest, [body])[0] == {TESTS["direct"]}
    assert dep_names.readers(manifest, [body], tree) == set()
    assert _reads_box(BOX, USES_BOX, old)


@pytest.mark.feature("gate-follows-changed-names")
def test_a_docstring_a_comment_and_a_main_block_change_no_name() -> None:
    old = '"""One."""\n\nLIMIT = 3\n\nif __name__ == "__main__":\n    print(LIMIT)\n'
    new = '"""Two."""\n\n# why\nLIMIT = 3\n\nif __name__ == "__main__":\n    print(LIMIT, LIMIT)\n'
    assert _run([("scripts/limits.py", old, new)]) == set()


@pytest.mark.feature("gate-follows-changed-names")
def test_a_class_body_change_reaches_the_readers_of_the_class() -> None:
    old = "class Box:\n    size = 1\n\n    def grow(self):\n        return 2\n"
    tree = {
        "scripts/box.py": old,
        "tests/test_direct.py": "from scripts.box import Box\n\n\ndef test_direct():\n    Box\n",
    }
    found = dep_names.readers(_manifest(), [("scripts/box.py", old, old.replace("size = 1", "size = 2"))], tree)
    assert found == {TESTS["direct"]}


BOX = "class Box:\n    size = 1\n\n    def grow(self, by: int = 1) -> int:\n        return by\n"


def _reads_box(new: str, reader: str, old: str = BOX, **files: str) -> bool:
    """Whether a test file counts as a user when scripts/box.py changes from old to new."""
    tree = {"scripts/box.py": new, "tests/test_direct.py": reader}
    tree |= {f"scripts/{name}.py": text for name, text in files.items()}
    manifest = _manifest(units=[*UNITS, "scripts/box.py::Box"], loading=["scripts/box.py::Box"])
    for name, text in files.items():
        for function in dep_names.read(text).functions:
            index = len(manifest["units"])
            manifest["units"].append(f"scripts/{name}.py::{function}")
            for test, found in manifest["tests"].items():
                if test.startswith("tests/test_direct.py::"):
                    found["units"].append(index)
    return bool(dep_names.readers(manifest, [("scripts/box.py", old, new)], tree))


SHRINK = f"{BOX}\n    def shrink(self):\n        return 0\n"
USES_BOX = "from scripts.box import Box\n\n\ndef test_direct():\n    assert Box().size\n"


@pytest.mark.feature("gate-follows-changed-names")
@pytest.mark.parametrize(
    ("old", "new"),
    [(BOX, SHRINK), (SHRINK, BOX), (BOX, BOX.replace("by: int = 1) -> int", "by: float = 1) -> float"))],
    ids=["added", "removed", "annotated-otherwise"],
)
def test_a_plain_method_nobody_names_reaches_no_reader_of_its_class(old: str, new: str) -> None:
    assert not _reads_box(new, USES_BOX, old)


@pytest.mark.feature("gate-follows-changed-names")
@pytest.mark.parametrize(
    "line",
    [
        "pytest.raises(AttributeError, lambda: Box().shrink())",
        "hasattr(Box, 'shrink')",
        "'shrink' in dir(Box)",
        "vars(Box)",
        "Box.__dict__",
        "Mock(spec=Box)",
        "create_autospec(Box)",
        "inspect.getmembers(Box())",
        "getattr(Box(), f'shr{end}')()",
        "getattr(Box(), 'shr' + end)()",
        "getattr(Box(), f'{start}{end}')()",
    ],
)
def test_code_that_names_a_method_or_walks_its_class_is_a_user_of_an_added_one(line: str) -> None:
    assert _reads_box(
        SHRINK,
        f"from scripts.box import Box\n\n\ndef test_direct():\n    try:\n        assert {line}\n    except (AttributeError, TypeError):\n        pass\n",
    )


@pytest.mark.feature("gate-follows-changed-names")
@pytest.mark.parametrize(
    ("lines", "used"),
    [
        ("    shrink = Box().size\n    assert shrink\n", False),
        ("    assert Box().size, 'the box can shrink'\n", False),
        ("    def inner(shrink):\n        return shrink\n\n    assert inner(Box().size)\n", False),
        ("    assert Box().size, 'calls box.shrink here'\n", False),
        ("    assert [getattr(Box(), one) for one in 'grow shrink'.split()]\n", True),
        ("    assert [getattr(Box(), one) for one in ('grow', 'shrink')]\n", True),
        ("    assert 'the box can shrink'.splitlines(), Box().size\n", False),
        ("    'Tell why Box().shrink is not asked.'\n    assert Box().size\n", False),
        ("    assert sorted([Box().size], shrink=str)\n", False),
        ("    patch.multiple(Box, shrink=1)\n", True),
        ("    double.configure_mock(shrink=1)\n", True),
        ("    match Box():\n        case Box(shrink=found):\n            assert found\n", True),
    ],
    ids=[
        "local",
        "prose",
        "parameter",
        "dotted-text",
        "split-text",
        "listed",
        "lines",
        "docstring",
        "keyword",
        "patched",
        "mocked",
        "pattern",
    ],
)
def test_a_word_spelled_like_an_added_method_is_a_use_only_where_it_can_be_looked_up(lines: str, used: bool) -> None:
    indented = "".join(f"    {line}" for line in lines.splitlines(keepends=True))
    reader = f"from scripts.box import Box\n\n\ndef test_direct():\n    try:\n{indented}    except (AttributeError, TypeError):\n        pass\n"
    assert _reads_box(SHRINK, reader) is used


@pytest.mark.feature("gate-follows-changed-names")
def test_an_added_method_a_class_body_or_a_function_head_uses_reaches_what_it_binds() -> None:
    old = "from scripts.box import Box\n\n\nclass Far(Box):\n    also = 1\n"
    far = old.replace("also = 1", "also = Box.shrink")
    head = "from scripts.box import Box\n\n\ndef far(given=Box.shrink):\n    return given\n"
    reader = "from scripts.far import {0}\n\n\ndef test_direct():\n    assert {0}\n"
    assert _reads_box(SHRINK, reader.format("Far"), far=far)
    assert _reads_box(SHRINK, reader.format("far"), far=head)
    assert not _reads_box(SHRINK, reader.format("Far"), far=old)
    assert not _reads_box(SHRINK, reader.format("far"), far=head.replace("given=Box.shrink", "shrink=1"))


@pytest.mark.feature("gate-follows-changed-names")
def test_code_that_walks_what_it_is_handed_is_a_user_of_an_added_method() -> None:
    walk = "def listed(given):\n    return dir(given)\n"
    tree = {
        "scripts/box.py": SHRINK,
        "scripts/walk.py": walk,
        "tests/test_far.py": "from scripts import box, walk\n\n\ndef test_far():\n    walk.listed(box.Box())\n",
    }
    manifest = _manifest(units=[UNITS[0], UNITS[1], "scripts/walk.py::listed"])
    assert dep_names.readers(manifest, [("scripts/box.py", BOX, SHRINK)], tree) == {TESTS["far"]}


@pytest.mark.feature("gate-follows-changed-names")
@pytest.mark.parametrize(
    "added",
    [
        "    def __len__(self):\n        return 0\n",
        "    def close(self):\n        return 0\n",
        "    @register\n    def shrink(self):\n        return 0\n",
        "    def shrink(self, by=count()):\n        return 0\n",
        "    shrink = 1\n",
    ],
    ids=["special", "known-outside", "decorated", "default-that-runs", "constant"],
)
def test_an_added_member_that_acts_without_its_name_reaches_every_reader_of_the_class(added: str) -> None:
    assert _reads_box(f"{BOX}\n{added}", USES_BOX)


@pytest.mark.feature("gate-follows-changed-names")
@pytest.mark.parametrize("head", ["class Box(Base):", "class Box(metaclass=Kind):", "@table\nclass Box:"])
def test_a_method_added_to_a_class_another_one_shapes_reaches_every_reader(head: str) -> None:
    old, new = (text.replace("class Box:", head) for text in (BOX, SHRINK))
    assert _reads_box(new, USES_BOX, old)


@pytest.mark.feature("gate-follows-changed-names")
@pytest.mark.parametrize(
    ("bases", "used"), [("Other, Box", True), ("Thread, Box", True), ("Plain, Box", False), ("Box", False)]
)
def test_a_method_added_beside_another_base_reaches_every_reader_when_that_base_can_hold_it(
    bases: str, used: bool
) -> None:
    other = "class Other:\n    def shrink(self):\n        return 1\n"
    both = f"from scripts.box import Box\n\n\nclass Plain:\n    pass\n\n\nclass Both({bases}):\n    pass\n"
    files = {"both": both} | ({"other": other} if "Other" in bases else {})
    assert _reads_box(SHRINK, USES_BOX, **files) is used


@pytest.mark.feature("gate-follows-changed-names")
def test_a_conftest_that_names_a_changed_constant_runs_every_test_below_it() -> None:
    change = ("scripts/limits.py", LIMITS, LIMITS.replace("OTHER = 4", "OTHER = 40"))
    tree = {**TREE, "tests/conftest.py": "from scripts.limits import OTHER\n"}
    assert dep_names.readers(_manifest(), [change], tree) == set(TESTS.values())


def _uses(text: str, name: str = "OTHER", **files: str) -> bool:
    """Whether a file outside the changed one, by its text, counts as a user of a changed name of scripts/limits.py."""
    old = f"{name} = 4\n"
    tree = {"scripts/limits.py": old, "tests/test_direct.py": text}
    tree |= {f"scripts/{file}.py": held for file, held in files.items()}
    return bool(dep_names.readers(_manifest(), [("scripts/limits.py", old, f"{name} = 40\n")], tree))


@pytest.mark.feature("gate-follows-changed-names")
@pytest.mark.parametrize(
    "text",
    [
        "from scripts import limits\n\n\ndef test_direct():\n    run = limits.LIMIT\n    assert run\n",
        "import subprocess\n\nfrom scripts import limits\n\n\ndef test_direct():\n    subprocess.run(limits.LIMIT)\n",
        "from scripts import limits\nfrom scripts.table import run\n\n\ndef test_direct():\n    assert run, limits\n",
        "from scripts import limits, table\n\n\ndef test_direct():\n    assert table.run, limits\n",
        "import pytest\n\nfrom scripts import limits\n\n\ndef test_direct():\n    assert vars(pytest.Item), limits\n",
        "from scripts import limits\n\n\ndef test_direct():\n    assert limits, 'a run of the tests'\n",
    ],
    ids=["local", "outside", "imported-elsewhere", "other-module", "all-names-of-an-outside-object", "prose"],
)
def test_a_word_that_belongs_to_the_file_itself_or_to_another_module_is_no_use_of_a_changed_name(text: str) -> None:
    assert not _uses(text, "run", table="run = 1\n")


@pytest.mark.feature("gate-follows-changed-names")
@pytest.mark.parametrize(
    "text",
    [
        "from scripts.limits import run as go\n\n\ndef test_direct():\n    assert go\n",
        "def test_direct():\n    from scripts.limits import run\n\n    assert run\n",
        "from scripts import limits as held\n\n\ndef test_direct():\n    assert held.run\n",
        "import scripts.limits\n\n\ndef test_direct():\n    assert scripts.limits.run\n",
        "from scripts import limits\n\n\ndef test_direct():\n    held = limits\n    assert held.run\n",
        "from scripts import limits\n\n\ndef test_direct(monkeypatch):\n    monkeypatch.setattr(limits, 'run', 1)\n",
        "def test_direct(monkeypatch):\n    monkeypatch.setattr('scripts.limits.run', 1)\n",
        "from unittest import mock\n\nfrom scripts import limits\n\n\ndef test_direct():\n    mock.patch.multiple(limits, run=1)\n",
        "from scripts.table import limits\n\n\ndef test_direct():\n    assert limits.run\n",
        "from scripts import limits\n\n\ndef test_direct():\n    assert vars(limits)\n",
        "import inspect\n\nfrom scripts import limits\n\n\ndef test_direct():\n    assert inspect.getmembers(limits)\n",
        "from scripts.limits import *\n\n\ndef test_direct():\n    assert run\n",
    ],
    ids=[
        "renamed",
        "inside-a-function",
        "module-renamed",
        "whole-path",
        "unknown-base",
        "text",
        "path-in-a-text",
        "patched-by-keyword",
        "handed-on",
        "all-names",
        "members",
        "star",
    ],
)
def test_every_way_to_name_a_changed_name_of_another_file_is_a_use(text: str) -> None:
    assert _uses(text, "run", table="from scripts import limits\n")


@pytest.mark.feature("gate-follows-changed-names")
@pytest.mark.parametrize(
    "stands_in",
    [
        "from scripts import limits\n\n\ndef __getattr__(name):\n    return getattr(limits, name)\n",
        "import sys\n\nfrom scripts import limits\n\nsys.modules[__name__] = limits\n",
    ],
    ids=["asked-for-names-it-lacks", "replaced-by-another-module"],
)
def test_a_module_that_answers_for_another_leads_to_the_changed_name(stands_in: str) -> None:
    text = "from scripts import front, limits\n\n\ndef test_direct():\n    assert front.run, limits\n"
    assert _uses(text, "run", front=stands_in)


@pytest.mark.feature("gate-follows-changed-names")
@pytest.mark.parametrize(
    "text",
    [
        "from scripts import table\n\n\ndef test_direct():\n    assert table.first('limits').run\n",
        "def test_direct(run, limits):\n    assert run, limits\n",
        'def test_direct():\n    """Hold limits and run."""\n',
        "from scripts import limits, table\n\n\ndef test_direct(monkeypatch):\n"
        "    monkeypatch.setattr(table, 'run', limits)\n",
        "from scripts import limits\n\n\nclass Held:\n    run = 1\n    own: 'run'\n\n\ndef test_direct():\n    Held, limits\n",
        "from scripts import limits\n\n\ndef test_direct(result):\n    assert result.run == limits.LIMIT\n",
    ],
    ids=[
        "a-word-is-no-module",
        "parameter",
        "docstring",
        "patched-on-another-module",
        "quoted-annotation",
        "attribute-of-an-unrelated-object",
    ],
)
def test_a_file_that_cannot_hold_the_module_or_names_another_is_no_user(text: str) -> None:
    assert not _uses(text, "run", table="def first(name):\n    return name\n")


@pytest.mark.feature("gate-follows-changed-names")
def test_a_module_of_the_same_name_in_another_folder_is_no_user() -> None:
    old = "run = 4\n"
    tree = {
        "scripts/lab/limits.py": old,
        "scripts/limits.py": "class Held:\n    pass\n",
        "tests/test_direct.py": "from scripts import limits\n\n\ndef test_direct():\n    assert limits.Held.run\n",
    }
    changed: list[tuple[str, str | None, str | None]] = [("scripts/lab/limits.py", old, "run = 40\n")]
    assert dep_names.readers(_manifest(), changed, tree) == set()
    tree["scripts/limits.py"] = "from scripts.lab import limits as Held\n"
    assert dep_names.readers(_manifest(), changed, tree) == {TESTS["direct"]}


@pytest.mark.feature("gate-follows-changed-names")
@pytest.mark.parametrize(
    ("path", "text", "used"),
    [
        ("scripts/lab/user.py", "from .limits import run\n\nOWN = run\n", True),
        ("scripts/lab/user.py", "from . import limits\n\nOWN = limits.run\n", True),
        ("scripts/lab/deep/user.py", "from ..limits import run\n\nOWN = run\n", True),
        ("scripts/other/user.py", "from .limits import run\n\nOWN = run\n", False),
    ],
)
def test_a_relative_import_means_the_module_beside_the_file(path: str, text: str, used: bool) -> None:
    old = "run = 4\n"
    name = path.removesuffix(".py").replace("/", ".")
    tree = {
        "scripts/lab/limits.py": old,
        "scripts/other/limits.py": old,
        path: text,
        "tests/test_direct.py": f"from {name} import OWN\n\n\ndef test_direct():\n    assert OWN\n",
    }
    changed: list[tuple[str, str | None, str | None]] = [("scripts/lab/limits.py", old, "run = 40\n")]
    assert bool(dep_names.readers(_manifest(), changed, tree)) == used


@pytest.mark.feature("gate-follows-changed-names")
@pytest.mark.parametrize(
    "text",
    [
        "import importlib\n\nlimits = importlib.import_module('scripts.' + 'limits')\n\n\ndef test_direct():\n"
        "    assert limits.run\n",
        "from scripts.table import first\n\n\ndef test_direct():\n    assert first().run, 'limits'\n",
        "CODE = 'from scripts import limits; print(limits.run)'\n\n\ndef test_direct():\n    exec(CODE)\n",
        "from scripts import (\n    limits,  # held\n    table,\n)\n\n\ndef test_direct():\n    held = limits or table\n"
        "    assert held.run\n",
        "from scripts import limits\n\n\ndef test_direct(monkeypatch):\n    held = limits\n"
        "    monkeypatch.setattr(held, 'run', 1)\n",
    ],
    ids=["computed-import", "returned-by-a-function", "code-in-a-text", "import-over-lines", "patched-on-an-unknown"],
)
def test_a_file_that_can_hold_the_module_some_other_way_is_a_user(text: str) -> None:
    assert _uses(text, "run", table="from scripts import limits\n\n\ndef first():\n    return limits\n")


SHOW = "def show(given):\n    return given.run\n"
SHOW_HELD = "def show(given):\n    return given.held.run\n"
BOTH = "from scripts import limits, reader\n\n"
ONE = "from scripts import limits\n\n"


WRITTEN = "from importlib import import_module\n\nfrom scripts import reader\n\n"


def _shown(hands: str, reader: str, old: str = "run = 4\n") -> bool:
    """Whether the test that ran show, whose file never imports the changed module, reruns once a file hands it."""
    tree = {"scripts/limits.py": old, "scripts/reader.py": reader, "tests/hands.py": hands}
    manifest = _manifest(units=["scripts/reader.py::show", "scripts/reader.py::Port.show"], loading=[])
    for test in manifest["tests"].values():
        test["units"] = []
    manifest["tests"][TESTS["direct"]]["units"] = [0, 1]
    changed: list[tuple[str, str | None, str | None]] = [("scripts/limits.py", old, old.replace("= 4", "= 40"))]
    found = dep_names.readers(manifest, changed, tree)
    assert found <= {TESTS["direct"]}
    return bool(found)


@pytest.mark.feature("gate-follows-changed-names")
@pytest.mark.parametrize(
    ("hands", "reader"),
    [
        (f"{BOTH}reader.show(limits)\n", SHOW),
        (f"{BOTH}reader.show(given=limits)\n", SHOW),
        (f"{BOTH}reader.show(*[limits])\n", SHOW),
        (f"{BOTH}held = limits\nreader.show(held)\n", SHOW),
        (f"{BOTH}for one in (limits,):\n    reader.show(one)\n", SHOW),
        (f"{BOTH}\ndef go(one=limits):\n    reader.show(one)\n", SHOW),
        (f"{BOTH}reader.first(limits)\n", f"def first(one):\n    show(one)\n\n\n{SHOW}"),
        (f"from functools import partial\n\n{BOTH}GO = partial(reader.show, limits)\n", SHOW),
        (
            f"{ONE}\ndef go(port):\n    port.show(limits)\n",
            "class Port:\n    def show(self, given):\n        given.run\n",
        ),
        (f"from types import SimpleNamespace\n\n{ONE}PORT = SimpleNamespace(held=limits)\n", SHOW_HELD),
        (f"{ONE}\ndef go(port):\n    port.held = limits\n", SHOW_HELD),
        (f"{BOTH}reader.Port(limits)\n", f"class Port:\n    held: object\n\n\n{SHOW_HELD}"),
        (
            f"{BOTH}reader.Port(limits)\n",
            f"class Port:\n    def __init__(self, one):\n        self.held = one\n\n\n{SHOW_HELD}",
        ),
        (f"{ONE}PORT = {{'held': limits}}\n", "def show(given):\n    return given['held'].run\n"),
        (f"import pytest\n\n{ONE}\n@pytest.fixture\ndef given():\n    return limits\n", SHOW),
        (
            "import importlib\n\nfrom scripts import reader\n\n"
            "reader.show(importlib.import_module('scripts.' + 'limits'))\n",
            SHOW,
        ),
        (f"{WRITTEN}reader.show(import_module('scripts.limits'))\n", SHOW),
        (f"{WRITTEN}held: object = import_module('scripts.limits')\nreader.show(held)\n", SHOW),
        (f"{WRITTEN}\ndef go(port):\n    port.held = import_module('scripts.limits')\n", SHOW_HELD),
    ],
    ids=[
        *("argument", "keyword", "starred", "renamed", "loop", "default", "through-two", "partial", "method"),
        *("object", "attribute", "field", "constructor", "key", "fixture", "computed-import"),
        *("written-import", "written-import-renamed", "written-import-attribute"),
    ],
)
def test_a_function_that_is_handed_the_module_is_a_user_though_its_file_never_imports_it(
    hands: str, reader: str
) -> None:
    assert _shown(hands, reader)


@pytest.mark.feature("gate-follows-changed-names")
def test_a_module_that_hands_itself_on_is_followed_to_the_function_that_takes_it() -> None:
    old = "import sys\n\nfrom scripts import reader\n\nrun = 4\n\n\ndef go():\n    reader.show(sys.modules[__name__])\n"
    assert _shown("", SHOW, old)


@pytest.mark.feature("gate-follows-changed-names")
@pytest.mark.parametrize(
    ("hands", "reader"),
    [
        (f"{BOTH}reader.show(limits.OTHER)\n", SHOW),
        (f"{BOTH}reader.show(1, limits)\n", "def show(given, other):\n    return given.run, other\n"),
        (f"{BOTH}reader.first(limits)\n", f"def first(given):\n    return given\n\n\n{SHOW}"),
        (f"{BOTH}\ndef go(limits):\n    reader.show(limits)\n", SHOW),
    ],
    ids=["only-a-value-of-it", "another-parameter", "a-namesake-in-another-function", "a-local-of-the-same-name"],
)
def test_a_parameter_nothing_hands_the_module_to_is_no_use_of_its_names(hands: str, reader: str) -> None:
    assert not _shown(hands, reader)


@pytest.mark.feature("gate-follows-changed-names")
@pytest.mark.parametrize(
    ("said", "used"),
    [("The limits of a run.", False), ("scripts.limits.limits", True), ("from scripts.limits import limits", True)],
    ids=["prose", "dotted-name", "code"],
)
def test_a_text_names_a_name_spelled_like_its_module_only_with_the_folder_of_the_module(said: str, used: bool) -> None:
    text = f"from scripts import limits\n\n\ndef test_direct():\n    assert limits.OTHER, '{said}'\n"
    assert _uses(text, "limits") is used


@pytest.mark.feature("gate-follows-changed-names")
def test_a_file_that_only_passes_itself_on_does_not_stand_in_for_what_it_imports() -> None:
    text = "from scripts import front\n\n\ndef test_direct():\n    held = str(front)\n    assert held.run\n"
    front = "import sys\n\nfrom scripts import limits\n\nLOADED = [limits.LIMIT, repr(sys.modules[__name__])]\n"
    assert not _uses(text, "run", front=front)


@pytest.fixture
def visited(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The files the follower looks at, in order."""
    seen: list[str] = []
    use = dep_names.Names.use

    def counted(self: dep_names.Names, path: str, words: dict[str, set[str]]) -> None:
        seen.append(path)
        use(self, path, words)

    monkeypatch.setattr(dep_names.Names, "use", counted)
    return seen


@pytest.mark.feature("test-plan-stops-once-nothing-is-left")
def test_a_changed_name_the_top_conftest_uses_reruns_every_test_and_is_followed_no_further(visited: list[str]) -> None:
    tree = {**TREE, "tests/conftest.py": "from scripts.limits import LIMIT\n"}
    change = ("scripts/limits.py", LIMITS, LIMITS.replace("LIMIT = 3", "LIMIT = 30"))
    assert dep_names.readers(_manifest(), [change], tree) == set(TESTS.values())
    assert {"tests/conftest.py", "scripts/derived.py"} <= set(visited)
    assert "scripts/user.py" not in visited


@pytest.mark.feature("test-plan-stops-once-nothing-is-left")
def test_a_file_that_uses_names_of_two_changed_files_is_looked_at_once_a_round(visited: list[str]) -> None:
    both = (
        "from scripts.limits import OTHER\nfrom scripts.table import READY\n\n\ndef test_direct():\n    OTHER, READY\n"
    )
    changed: list[tuple[str, str | None, str | None]] = [
        ("scripts/limits.py", LIMITS, LIMITS.replace("OTHER = 4", "OTHER = 40")),
        ("scripts/table.py", TREE["scripts/table.py"], "ROWS = []\nREADY = False\n"),
    ]
    tree = {path: text for path, text in TREE.items() if path.startswith("scripts/")}
    found = dep_names.readers(_manifest(), changed, {**tree, "tests/test_direct.py": both})
    assert found == {TESTS["direct"]}
    assert visited.count("tests/test_direct.py") == 2


@pytest.mark.feature("gate-follows-changed-names")
@pytest.mark.parametrize("broken", ["scripts/limits.py", "scripts/derived.py"])
def test_a_file_that_does_not_parse_runs_every_test(broken: str) -> None:
    new = "LIMIT = (\n" if broken == "scripts/limits.py" else LIMITS.replace("LIMIT = 3", "LIMIT = 30")
    tree = {**TREE, "scripts/derived.py": "from scripts.limits import LIMIT\nLIMIT = (\n"}
    assert dep_names.readers(_manifest(), [("scripts/limits.py", LIMITS, new)], tree) == set(TESTS.values())


@pytest.mark.feature("gate-follows-changed-names")
def test_a_change_without_code_to_follow_reads_no_tree(tmp_path: Path) -> None:
    changed: list[tuple[str, str | None, str | None]] = [("docs/a.md", None, None), ("tests/test_a.py", "A = 1", "")]
    assert dep_names.readers_at(_manifest(), changed, tmp_path, "HEAD") == set()


def _git(root: Path, *args: str) -> str:
    identity = ["-c", "user.name=ci", "-c", "user.email=ci@example.invalid", "-c", "commit.gpgsign=false"]
    return subprocess.run(
        ["git", *identity, *args], cwd=root, check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.mark.feature("gate-follows-changed-names")
def test_a_listed_folder_reruns_its_test_only_when_it_holds_other_names(tmp_path: Path) -> None:
    for path in ("README.md", "pages/one.md", "pages/deep/two.md"):
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text("x")
    _git(tmp_path, "init", "-q")

    def commit() -> str:
        _git(tmp_path, "add", "-A")
        _git(tmp_path, "commit", "-qm", "step")
        return _git(tmp_path, "rev-parse", "HEAD")

    listed = {"root": "./", "pages": "pages/", "deep": "pages/deep/", "gone": "absent/"}
    tests = {name: {"units": [], "files": [folder], "escapes": False} for name, folder in listed.items()}
    manifest: dict[str, Any] = {"commit": commit(), "units": [], "tests": tests}
    (tmp_path / "pages/one.md").write_text("changed")
    assert dep_manifest.relisted(manifest, tmp_path, commit()) == set()
    (tmp_path / "pages/deep/three.md").write_text("x")
    assert dep_manifest.relisted(manifest, tmp_path, commit()) == {"deep"}
    (tmp_path / "pages/new").mkdir()
    (tmp_path / "pages/new/four.md").write_text("x")
    assert dep_manifest.relisted(manifest, tmp_path, commit()) == {"deep", "pages"}
    (tmp_path / "README.md").unlink()
    assert dep_manifest.relisted(manifest, tmp_path, commit()) == {"deep", "pages", "root"}


@pytest.mark.feature("gate-follows-changed-names")
def test_the_gate_planner_runs_the_readers_of_a_changed_constant_and_reuses_the_rest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for path, text in TREE.items():
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text(text)
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "base")
    base = _git(tmp_path, "rev-parse", "HEAD")
    (tmp_path / "scripts/limits.py").write_text(LIMITS.replace("LIMIT = 3", "LIMIT = 30"))
    _git(tmp_path, "commit", "-qam", "head")
    assert dep_names.sources(tmp_path, base) == TREE
    monkeypatch.setattr(ci_test_plan, "find_record", lambda *_: ({"id": 7}, _manifest(commit=base)))
    monkeypatch.setattr(ci_test_plan.rate_limit, "report", lambda *_: None)
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    out = tmp_path / "reused.json"
    arguments = ["--repository", "o/r", "--head", "HEAD", "--repo", str(tmp_path), "--out", str(out), "--before", "z"]
    assert ci_test_plan.main(arguments) == 0
    assert json.loads(out.read_text())["tests"] == sorted([TESTS["loaded"], TESTS["plain"]])
    assert "4 of 6 tests invalidated, 2 reused" in capsys.readouterr().out


@pytest.mark.feature("test-plan-stops-once-nothing-is-left")
def test_reading_a_file_asks_each_statement_for_its_parts_once(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[ast.AST] = []
    listed = ast.iter_child_nodes

    def children(node: ast.AST) -> Iterator[ast.AST]:
        asked.append(node)
        return listed(node)

    monkeypatch.setattr(ast, "iter_child_nodes", children)
    dep_names.read(
        "import pytest\nfrom scripts import limits\n\nHELD = [limits]\n\n\n@pytest.fixture\ndef walked_once():\n"
        "    kept = limits\n    return kept\n\n\nclass Holder:\n    size: int = 3\n\n    def method(self, given=limits):\n"
        "        self.kept = given\n"
    )
    statements = [ast.unparse(node) for node in asked if isinstance(node, ast.stmt)]
    assert len(statements) == 10
    assert sorted(statements) == sorted(set(statements))


HELD_IN_MANY = """
from scripts import dep_names

COUNT = 40
dep_names.HANDS = 5
hands = "".join(f"box.hand_{index} = limits\\n" for index in range(COUNT))
tree = {"scripts/limits.py": "LIMIT = 4\\n", "scripts/box.py": f"from scripts import limits\\n\\nbox = object()\\n{hands}"}
for index in range(COUNT):
    tree[f"tests/test_{index}.py"] = f"def test_one(box):\\n    assert box.hand_{index}.LIMIT\\n"
tests = {f"tests/test_{index}.py::test_one": {"units": [], "files": [], "escapes": False} for index in range(COUNT)}
found = dep_names.readers({"units": [], "tests": tests}, [("scripts/limits.py", "LIMIT = 3\\n", "LIMIT = 4\\n")], tree)
print(len(found), *sorted(found))
"""


@pytest.mark.feature("gate-follows-changed-names")
def test_a_wide_change_names_the_same_tests_under_every_hash_seed() -> None:
    def planned(seed: str) -> str:
        return subprocess.run(
            [sys.executable, "-c", HELD_IN_MANY],
            cwd=Path(__file__).resolve().parents[1],
            env={**os.environ, "PYTHONHASHSEED": seed},
            check=True,
            capture_output=True,
            text=True,
        ).stdout

    first = planned("1")
    assert first == planned("2")
    assert first.split()[0] == "40"


@pytest.mark.feature("gate-follows-changed-names")
def test_an_import_circle_leads_to_a_module_whichever_name_is_asked_first() -> None:
    circle = [f"scripts/one_{index}.py" for index in range(20)]
    taken = "".join(f"from scripts.one_{index} import VALUE\n" for index in range(20))
    tree = {
        "scripts/limits.py": "LIMIT = 3\n",
        "scripts/three.py": "from scripts.limits import LIMIT as VALUE\n",
        "scripts/two.py": f"{taken}from scripts.three import VALUE\n",
        "scripts/alone.py": "from scripts.other import VALUE\n",
        "scripts/other.py": "from scripts.alone import VALUE\n",
        **dict.fromkeys(circle, "from scripts.two import VALUE\n"),
    }
    names = dep_names.Names(tree, set())
    asked = ["scripts.two.VALUE", *(f"scripts.one_{index}.VALUE" for index in range(20))]
    assert [target for target in asked if not names.leads(target, "scripts/limits.py")] == []
    assert not names.leads("scripts.alone.VALUE", "scripts/limits.py")
    assert not names.leads("scripts.other.VALUE", "scripts/limits.py")
