"""A changed Python file outside hooks, scripts and tests reruns the tests recorded to read it, or every test."""

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from scripts import dep_manifest

ROOT = Path(__file__).resolve().parents[2]
GUARD = "profiles/package/roles/_guards/order_limit.py"
SPARE = "profiles/package/roles/_guards/spare.py"
IMPORTER = "tests/test_import.py::test_one"
CHILD = "tests/test_child.py::test_one"
BESIDE = "tests/test_child.py::test_two"
ESCAPED = "tests/test_escaped.py::test_one"
OTHER = "tests/test_other.py::test_one"
UNTOLD = "tests/test_untold.py::test_one"


def _record() -> dict[str, Any]:
    tests: dict[str, dict[str, Any]] = {
        test: {"units": [], "files": [], "escapes": False} for test in (IMPORTER, CHILD, BESIDE, ESCAPED, OTHER)
    }
    tests[CHILD]["files"] = [GUARD]
    tests[ESCAPED]["escapes"] = True
    imports: dict[str, list[str] | None] = {test.split("::")[0]: [] for test in tests}
    imports["tests/test_import.py"] = [GUARD]
    return {"version": 2, "commit": "c", "environment": "e", "units": [], "imports": imports, "tests": tests}


@pytest.mark.feature("planner-names-outside-python-readers")
def test_a_changed_guard_names_only_its_readers() -> None:
    hit, cause = dep_manifest.invalidated(_record(), [(GUARD, "A = 1\n", "A = 2\n")])
    assert cause is None
    assert hit == {IMPORTER, CHILD, BESIDE, ESCAPED}
    assert dep_manifest.plan(_record(), [(GUARD, "A = 1\n", "A = 2\n")], "1")["tests"] == [OTHER]


@pytest.mark.feature("planner-names-outside-python-readers")
@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        (SPARE, "A = 1\n", "A = 2\n"),
        (GUARD, None, "A = 1\n"),
        (GUARD, "A = 1\n", None),
        ("setup.py", "A = 1\n", "A = 2\n"),
    ],
    ids=["unrecorded", "added", "removed", "at the root"],
)
def test_a_file_whose_readers_are_unknown_names_every_test(path: str, old: str | None, new: str | None) -> None:
    record = _record()
    record["tests"][OTHER]["files"] = ["setup.py"]
    assert dep_manifest.invalidated(record, [(path, old, new)]) == (set(record["tests"]), path)


@pytest.mark.feature("planner-names-outside-python-readers")
def test_an_unrecorded_file_beside_a_recorded_one_names_every_test() -> None:
    record = _record()
    changed: list[dep_manifest.Change] = [(GUARD, "A = 1\n", "A = 2\n"), (SPARE, "A = 1\n", "A = 2\n")]
    assert dep_manifest.invalidated(record, changed) == (set(record["tests"]), SPARE)


@pytest.mark.feature("planner-names-outside-python-readers")
def test_a_record_that_never_names_imports_names_every_test() -> None:
    record = _record()
    del record["imports"]
    assert dep_manifest.invalidated(record, [(GUARD, "A = 1\n", "A = 2\n")]) == (set(record["tests"]), GUARD)


@pytest.mark.feature("planner-names-outside-python-readers")
def test_a_module_without_a_whole_report_reruns_with_the_readers() -> None:
    record = _record()
    record["tests"][UNTOLD] = {"units": [], "files": [], "escapes": False}
    record["imports"]["tests/test_untold.py"] = None
    hit, cause = dep_manifest.invalidated(record, [(GUARD, "A = 1\n", "A = 2\n")])
    assert cause is None
    assert hit == {IMPORTER, CHILD, BESIDE, ESCAPED, UNTOLD}


@pytest.mark.feature("planner-names-outside-python-readers")
def test_the_manifest_keeps_the_imports_of_each_module_and_null_without_a_whole_report(tmp_path: Path) -> None:
    rows: list[dict[str, Any]] = [
        {"test": IMPORTER, "files": [], "escapes": False, "imports": [GUARD]},
        {"test": OTHER, "files": [], "escapes": False, "imports": []},
        {"test": UNTOLD, "files": [], "escapes": False},
    ]
    parts: list[dict[str, Any]] = []
    for number, row in enumerate(rows):
        report = tmp_path / f"{number}.jsonl"
        report.write_text(f"{json.dumps(row)}\n")
        parts.append(dep_manifest.build(tmp_path / ".coverage", [report], tmp_path, "c", "e"))
    packed = json.dumps(dep_manifest.pack(dep_manifest.merge(parts, "c", "e")))
    assert dep_manifest.unpack(json.loads(packed))["imports"] == {
        "tests/test_import.py": [GUARD],
        "tests/test_other.py": [],
        "tests/test_untold.py": None,
    }


def _git(repo: Path, *args: str) -> str:
    identity = ["-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]
    done = subprocess.run(["git", "-C", str(repo), *identity, *args], check=True, capture_output=True, text=True)
    return done.stdout.strip()


@pytest.mark.feature("planner-names-outside-python-readers")
@pytest.mark.parametrize(
    ("texts", "early"),
    [(("A = 1\n", "A = 2\n"), None), ((None, "A = 1\n"), GUARD), (("A = 1\n", None), GUARD)],
    ids=["changed", "added", "removed"],
)
def test_the_early_answer_leaves_a_changed_guard_to_the_record(
    tmp_path: Path, texts: tuple[str | None, str | None], early: str | None
) -> None:
    _git(tmp_path, "init", "-q")
    guard, commits = tmp_path / GUARD, list[str]()
    guard.parent.mkdir(parents=True)
    for text in texts:
        guard.unlink(missing_ok=True)
        if text is not None:
            guard.write_text(text)
        _git(tmp_path, "add", "-A")
        _git(tmp_path, "commit", "-q", "--allow-empty", "-m", "x")
        commits.append(_git(tmp_path, "rev-parse", "HEAD"))
    assert dep_manifest.global_change(tmp_path, commits[0], commits[1]) == early


def _rows(root: Path, files: dict[str, str]) -> dict[str, dict[str, Any]]:
    """Run the test modules among the files in one nested session under the recorder and return each test's report."""
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    (root / "suite").mkdir()
    for name in ("dep_inputs", "dep_child", "dep_git"):
        text = (ROOT / "tests" / f"{name}.py").read_text().replace("from tests.dep_", "from suite.dep_")
        (root / "suite" / f"{name}.py").write_text(text)
    modules = [name for name in files if Path(name).name.startswith("test_")]
    paths = {"PYTHONPATH": f"{root}:{ROOT}", "DEP_INPUTS_DIR": str(root / "inputs"), "PYTEST_ADDOPTS": ""}
    done = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "suite.dep_inputs", "-p", "no:cacheprovider", *modules],
        cwd=root,
        env={**os.environ, **paths},
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    lines = [line for report in (root / "inputs").glob("*.jsonl") for line in report.read_text().splitlines()]
    return {row["test"]: row for row in map(json.loads, lines)}


PACKAGE = {
    "tests/__init__.py": "",
    "guards/__init__.py": "",
    "guards/limit.py": "from guards import base\nVALUE = base.VALUE\n",
    "guards/base.py": "VALUE = 1\n",
    "guards/spare.py": "VALUE = 2\n",
}
LIMIT = ["guards/__init__.py", "guards/base.py", "guards/limit.py"]


@pytest.mark.feature("planner-names-outside-python-readers")
@pytest.mark.parametrize(
    "script",
    [
        "from guards import limit\ndef test_one():\n    assert limit.VALUE\n",
        "def test_one():\n    from guards.limit import VALUE\n    assert VALUE\n",
        "from tests import kit\ndef test_one():\n    assert kit.limit.VALUE\n",
        "import sys\nfrom guards import limit\nsys.modules.pop('guards.limit', None)\ndef test_one():\n    assert limit.VALUE\n",
    ],
    ids=["at the top", "inside a test", "through a helper", "dropped again"],
)
def test_a_report_names_the_outside_files_its_module_imports_and_no_other(tmp_path: Path, script: str) -> None:
    files = {
        **PACKAGE,
        "tests/kit.py": "from guards import limit\n",
        "tests/test_a.py": script,
        "tests/test_b.py": script,
        "tests/test_c.py": "def test_one():\n    pass\n",
    }
    rows = _rows(tmp_path, files)
    assert {test: row.get("imports") for test, row in rows.items()} == {
        "tests/test_a.py::test_one": LIMIT,
        "tests/test_b.py::test_one": LIMIT,
        "tests/test_c.py::test_one": [],
    }
    assert [row["files"] for row in rows.values()] == [[], [], []]


@pytest.mark.feature("planner-names-outside-python-readers")
def test_a_plugin_a_conftest_names_counts_for_every_module_below_it(tmp_path: Path) -> None:
    files = {
        **PACKAGE,
        "tests/conftest.py": "pytest_plugins = ['guards.limit']\n",
        "tests/test_a.py": "def test_one():\n    pass\n",
    }
    assert _rows(tmp_path, files)["tests/test_a.py::test_one"]["imports"] == LIMIT


@pytest.mark.feature("planner-names-outside-python-readers")
def test_a_file_imported_by_its_bare_name_and_dropped_in_a_teardown_is_named(tmp_path: Path) -> None:
    script = (
        "import sys\nimport pytest\n@pytest.fixture\ndef spare(monkeypatch):\n"
        "    monkeypatch.syspath_prepend('guards')\n    import spare\n    yield spare\n    del sys.modules['spare']\n"
        "def test_one(spare):\n    assert spare.VALUE\n"
    )
    rows = _rows(tmp_path, {**PACKAGE, "tests/test_a.py": script, "tests/test_b.py": "def test_one():\n    pass\n"})
    assert rows["tests/test_a.py::test_one"]["imports"] == ["guards/spare.py"]
    assert rows["tests/test_b.py::test_one"]["imports"] == []


@pytest.mark.feature("planner-names-outside-python-readers")
def test_the_text_a_helper_reads_while_it_loads_counts_for_each_of_its_importers(tmp_path: Path) -> None:
    files = {
        **PACKAGE,
        "tests/kit.py": "from pathlib import Path\nTEXT = Path('guards/spare.py').read_text()\n",
        "tests/test_a.py": "from tests import kit\ndef test_one():\n    assert kit.TEXT\n",
        "tests/test_b.py": "from tests import kit\ndef test_one():\n    assert kit.TEXT\n",
        "tests/test_c.py": "def test_one():\n    pass\n",
    }
    rows = _rows(tmp_path, files)
    assert {test: row["files"] for test, row in rows.items()} == {
        "tests/test_a.py::test_one": ["guards/spare.py"],
        "tests/test_b.py::test_one": ["guards/spare.py"],
        "tests/test_c.py::test_one": [],
    }


@pytest.mark.feature("recorder-survives-any-collected-file")
def test_a_collected_text_file_is_recorded_as_read_and_never_parsed(tmp_path: Path) -> None:
    files = {
        "tests/__init__.py": "",
        "tests/test_failure.txt": (ROOT / "tests/fixtures/queue_retry/test_failure.txt").read_text(),
        "tests/test_steps.txt": "0123 is no Python\n\n>>> 1 + 1\n2\n",
        "tests/test_a.py": "def test_one():\n    pass\n",
    }
    rows = _rows(tmp_path, files)
    steps = "tests/test_steps.txt::test_steps.txt"
    assert {test: row.get("reasons") for test, row in rows.items()} == {
        "tests/test_a.py::test_one": None,
        steps: [["read.unparsed", "tests/test_steps.txt", False]],
    }
    assert "tests/test_steps.txt" in rows[steps]["files"]


@pytest.mark.feature("recorder-survives-any-collected-file")
def test_a_python_file_that_can_not_be_parsed_marks_only_its_readers(tmp_path: Path) -> None:
    files = {
        "tests/__init__.py": "",
        "tests/kit.py": "from pathlib import Path\nPath(__file__).write_text('0123abc\\n')\n",
        "tests/test_a.py": "from tests import kit\ndef test_one():\n    assert kit\n",
        "tests/test_b.py": "def test_one():\n    pass\n",
    }
    rows = _rows(tmp_path, files)
    mark = ["read.unparsed", "tests/kit.py", False]
    assert mark in rows["tests/test_a.py::test_one"]["reasons"]
    assert mark not in rows["tests/test_b.py::test_one"].get("reasons", [])
