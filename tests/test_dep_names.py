"""A changed module level name runs the tests that can see it, though they ran no line of its file."""

import json
import subprocess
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
    """The bare call that fills the table can touch every name of the modules it names, limits and table."""
    change = ("scripts/limits.py", LIMITS, LIMITS.replace("LIMIT = 3", "LIMIT = 30"))
    assert dep_manifest.invalidated(_manifest(), [change]) == (set(), None)
    assert _run([change]) == {"direct", "far", "table", "every", "loaded"}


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


CLOCK = '"""Waits, and reads json."""\n\nimport os\nimport time\nfrom pathlib import Path\n\nHOME = Path("x")\n\n\ndef wait():\n    return time.sleep(0)\n\n\ndef other():\n    return 1\n'
CLOCK_TREE = {
    "scripts/clock.py": CLOCK,
    "tests/conftest.py": "import json\nimport os\nimport time\n\nfrom scripts import clock\n\n\ndef ready():\n    return clock.other(), time.time()\n",
    "tests/test_waits.py": "from scripts import clock\n\n\ndef test_waits():\n    clock.wait()\n",
    "tests/test_other.py": "import time\n\nfrom scripts import clock\n\n\ndef test_other():\n    assert clock.other() and time.time()\n",
    "tests/test_patched.py": 'def test_patched(monkeypatch):\n    monkeypatch.setattr("scripts.clock.time", None)\n',
    "tests/test_reached.py": "from scripts import clock\n\n\ndef test_reached():\n    assert clock.time\n",
    "tests/test_taken.py": "from scripts.clock import time\n\n\ndef test_taken():\n    assert time\n",
    "tests/test_loads.py": "import importlib\n\n\ndef test_loads():\n    importlib.import_module('scripts.clock')\n",
}
CLOCK_RAN = {"waits": [0, 1], "other": [1], "patched": [1], "reached": [1], "taken": [1], "loads": [1, 2]}
CLOCK_TESTS = {name: f"tests/test_{name}.py::test_{name}" for name in CLOCK_RAN}


def _picked(new: str, **files: str) -> set[str]:
    """The tests the gate runs again for a changed scripts/clock.py, whose other function every test ran."""
    manifest: dict[str, Any] = {
        "version": 2,
        "commit": "base",
        "units": ["scripts/clock.py::wait", "scripts/clock.py::other", "scripts/clock.py::<module>"],
        "loading": [],
        "tests": {CLOCK_TESTS[name]: {"units": ran, "files": [], "escapes": False} for name, ran in CLOCK_RAN.items()},
    }
    changed: list[tuple[str, str | None, str | None]] = [("scripts/clock.py", CLOCK, new)]
    changed += [(path, None, text) for path, text in files.items() if path.startswith("scripts/")]
    tree = {**CLOCK_TREE, "scripts/clock.py": new, **files}
    plan = dep_manifest.plan(manifest, changed, "1", lambda: dep_names.readers(manifest, changed, tree))
    return {name for name, test in CLOCK_TESTS.items() if test not in plan["tests"]}


@pytest.mark.feature("gate-follows-changed-imports")
@pytest.mark.parametrize(
    ("old", "new", "picked"),
    [
        ("import os\n", "import json\nimport os\n", {"loads"}),
        ("import os\n", "", {"loads"}),
        ("import os\nimport time\n", "import time\nimport os\n", {"loads"}),
        ("import time\n", "from time import monotonic as time\n", {"loads", "waits", "patched", "reached", "taken"}),
    ],
)
def test_a_changed_standard_library_import_runs_the_tests_that_load_the_file_or_see_the_name(
    old: str, new: str, picked: set[str]
) -> None:
    assert _picked(CLOCK.replace(old, new)) == picked


@pytest.mark.feature("gate-follows-changed-imports")
@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("import os\n", "import os\nfrom scripts import limits\n"),
        ("import os\n", "import os\nfrom . import limits\n"),
        ("import os\n", "import os\nimport yaml\n"),
        ("import os\n", "import os, yaml\n"),
        ("import os\n", "from __future__ import annotations\nimport os\n"),
        ("import os\n", "import os\nfrom json import *\n"),
        ("import os\n", "import os\nfrom json import dmps\n"),
        ("import os\n", "import os\nfrom io import open\n"),
        ("import os\n", "import os; import json\n"),
        ("import os\n", "import os\ntry:\n    import json\nexcept ImportError:\n    json = None\n"),
        ("import os\n", "import os\nimport time as os\n"),
        ("import os\n", "import os\nimport json as wait\n"),
        ("import os\n", "import os\nEXTRA = 1\n"),
        ("from pathlib import Path\n", "from pathlib import PurePath as Path\n"),
        ("import os\n", "import (\n"),
    ],
)
def test_an_import_that_can_change_what_our_code_loads_or_that_cannot_be_judged_runs_every_test(
    old: str, new: str
) -> None:
    assert _picked(CLOCK.replace(old, new)) == set(CLOCK_TESTS)


@pytest.mark.feature("gate-follows-changed-imports")
@pytest.mark.parametrize("path", ["scripts/queue.py", "scripts/queue/__init__.py"])
def test_an_import_that_one_of_our_own_files_can_answer_runs_every_test(path: str) -> None:
    new = CLOCK.replace("import os\n", "import os\nimport queue\n")
    assert _picked(new) == {"loads"}
    assert _picked(new, **{path: "X = 1\n"}) == set(CLOCK_TESTS)


@pytest.mark.feature("gate-follows-changed-imports")
def test_a_caller_that_follows_no_names_keeps_every_test_that_ran_the_file() -> None:
    new = CLOCK.replace("import os\n", "import json\nimport os\n")
    units = ["scripts/clock.py::wait", "scripts/clock.py::other"]
    assert dep_manifest.affected_units(units, [("scripts/clock.py", CLOCK, new)]) == {0, 1}
    assert dep_manifest.affected_units(units, [("scripts/clock.py", CLOCK, new)], followed=True) == set()


@pytest.mark.feature("gate-follows-changed-imports")
@pytest.mark.parametrize(
    ("body", "reached"),
    [
        ("from scripts import clock as c\n\n\ndef test_other():\n    assert c.time\n", True),
        ("from scripts import clock\n\n\ndef test_other():\n    assert vars(clock)['time']\n", True),
        (
            "from scripts import clock\n\n\ndef test_other(monkeypatch):\n    monkeypatch.setattr(clock, 'time', 1)\n",
            True,
        ),
        ("from scripts.clock import *\n\n\ndef test_other():\n    assert time\n", True),
        ("from scripts import clock\n\n\ndef test_other():\n    assert len(dir(clock)) == 9\n", True),
        ("from scripts import timing\n\n\ndef test_other():\n    assert timing.time\n", True),
        (
            "from scripts import clock\n\n\ndef test_other(args):\n    assert vars(args)['time'] and clock.other()\n",
            False,
        ),
        ("from scripts import clock\n\n\ndef test_other(row):\n    assert row.time and clock.other()\n", False),
        ("from scripts import clock\n\n\ndef test_other():\n    assert clock.other() == 'time'\n", False),
    ],
)
def test_a_changed_import_reaches_a_test_only_through_the_module(body: str, reached: bool) -> None:
    new = CLOCK.replace("import time\n", "from time import monotonic as time\n")
    files = {"scripts/timing.py": "from scripts.clock import *\n", "tests/test_other.py": body}
    assert ("other" in _picked(new, **files)) is reached


@pytest.mark.feature("gate-follows-changed-names")
def test_a_changed_bare_call_touches_every_name_of_the_module_it_names() -> None:
    old = TREE["scripts/fills.py"]
    assert "table" in _run([("scripts/fills.py", old, old.replace("limits.LIMIT", "7"))])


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


@pytest.mark.feature("gate-follows-changed-names")
def test_a_conftest_that_names_a_changed_constant_runs_every_test_below_it() -> None:
    change = ("scripts/limits.py", LIMITS, LIMITS.replace("OTHER = 4", "OTHER = 40"))
    tree = {**TREE, "tests/conftest.py": "from scripts.limits import OTHER\n"}
    assert dep_names.readers(_manifest(), [change], tree) == set(TESTS.values())


@pytest.fixture
def visited(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The files the follower looks at, in order."""
    seen: list[str] = []
    use = dep_names.Names.use

    def counted(self: dep_names.Names, path: str, words: set[str]) -> None:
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
    assert json.loads(out.read_text())["tests"] == [TESTS["plain"]]
    assert "5 of 6 tests invalidated, 1 reused" in capsys.readouterr().out
