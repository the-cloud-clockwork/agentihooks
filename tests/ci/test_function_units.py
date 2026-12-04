import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
from coverage import CoverageData

from scripts import ci_select, dep_manifest
from scripts.ci_lab import expand_tests
from scripts.ci_mutation import plan

SOURCE = "VALUE = 1\n\ndef first():\n    return VALUE\n\ndef second():\n    return 2\n"
CALLERS = {"tests/test_one.py", "tests/test_two.py"}
ALL = CALLERS | {"tests/test_other.py", "tests/test_importer.py"}


def measured(root: Path) -> dict[str, Any]:
    package = root / "hooks"
    package.mkdir()
    source = package / "sample.py"
    source.write_text(SOURCE)
    data = CoverageData(basename=str(root / ".coverage"))
    for test, lines in {
        "tests/test_one.py": [4],
        "tests/test_two.py": [4],
        "tests/test_other.py": [7],
        "tests/test_importer.py": [1, 3, 6],
    }.items():
        data.set_context(f"{test}::test_value|run")
        data.add_lines({str(source): lines})
    data.write()
    return dep_manifest.build(root / ".coverage", [], root, "base", "py3.12")


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *args], check=True, text=True, capture_output=True).stdout.strip()


def selected(
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    replacement: str,
    move_base: bool = False,
) -> set[str]:
    manifest = measured(root)
    (root / "tests").mkdir()
    for test in ALL:
        (root / test).write_text("def test_value():\n    pass\n")
    (root / ".test_durations").write_text(json.dumps({}))
    git(root, "init", "-b", "probe")
    git(root, "config", "user.name", "CI")
    git(root, "config", "user.email", "ci@example.invalid")
    git(root, "add", "hooks/sample.py", "tests", ".test_durations")
    git(root, "commit", "-m", "Base")
    base = git(root, "rev-parse", "HEAD")
    (root / "hooks/sample.py").write_text(replacement)
    git(root, "add", "hooks/sample.py")
    git(root, "commit", "-m", "Change")
    if move_base:
        git(root, "branch", "advanced", base)
        git(root, "switch", "advanced")
        (root / "hooks/sample.py").write_text(replacement)
        (root / "base-note.txt").write_text("Another base commit\n")
        git(root, "add", "hooks/sample.py", "base-note.txt")
        git(root, "commit", "-m", "Advance base independently")
        base = git(root, "rev-parse", "HEAD")
        git(root, "switch", "probe")
    monkeypatch.setattr(ci_select, "find_record", lambda *args: ({"id": 1}, manifest))
    assert (
        ci_select.main(
            [
                "--root",
                str(root),
                "--base",
                base,
                "--head",
                "HEAD",
                "--event",
                "pull_request",
                "--legs",
                "20",
                "--repository",
                "example/repo",
            ]
        )
        == 0
    )
    return {
        test
        for line in capsys.readouterr().out.splitlines()
        if line.startswith("files_")
        for test in line.partition("=")[2].split()
    }


@pytest.mark.feature("recorded-function-units")
def test_recorded_function_calls_do_not_acquire_a_module_unit(tmp_path: Path) -> None:
    manifest = measured(tmp_path)
    found = manifest["tests"]["tests/test_one.py::test_value"]
    assert [manifest["units"][index] for index in found["units"]] == ["hooks/sample.py::first"]


@pytest.mark.feature("recorded-function-units")
def test_a_function_body_change_selects_every_caller_and_drops_import_only_tests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert selected(tmp_path, monkeypatch, capsys, SOURCE.replace("return VALUE", "return VALUE + 1")) == CALLERS


@pytest.mark.feature("recorded-function-units")
def test_a_module_level_change_keeps_every_recorded_executor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert selected(tmp_path, monkeypatch, capsys, SOURCE.replace("VALUE = 1", "VALUE = 2")) == ALL


@pytest.mark.feature("recorded-function-units")
def test_a_module_level_change_invalidates_function_only_records() -> None:
    manifest = {
        "version": 2,
        "units": ["hooks/sample.py::first", "hooks/sample.py::second"],
        "tests": {
            "one": {"units": [0], "files": [], "escapes": False},
            "other": {"units": [1], "files": [], "escapes": False},
        },
    }
    hit, global_input = dep_manifest.invalidated(
        manifest, [("hooks/sample.py", SOURCE, SOURCE.replace("VALUE = 1", "VALUE = 2"))]
    )
    assert hit == {"one", "other"}
    assert global_input is None


CLASS_SOURCE = "class Box:\n    value = 1\n    def first(self):\n        return self.value\n    def other(self):\n        return 2\n"


@pytest.mark.feature("recorded-function-units")
def test_class_bodies_and_methods_record_their_own_execution_units(tmp_path: Path) -> None:
    source = tmp_path / "hooks/sample.py"
    source.parent.mkdir()
    source.write_text(CLASS_SOURCE)
    data = CoverageData(basename=str(tmp_path / ".coverage"))
    for test, lines in {"class": [2, 3, 5], "method": [4]}.items():
        data.set_context(f"tests/test_{test}.py::test_value|run")
        data.add_lines({str(source): lines})
    data.write()
    manifest = dep_manifest.build(tmp_path / ".coverage", [], tmp_path, "base", "py3.12")
    found = manifest["tests"]["tests/test_class.py::test_value"]
    assert [manifest["units"][index] for index in found["units"]] == ["hooks/sample.py::Box"]
    method = manifest["tests"]["tests/test_method.py::test_value"]
    assert [manifest["units"][index] for index in method["units"]] == ["hooks/sample.py::Box.first"]


@pytest.mark.feature("recorded-function-units")
@pytest.mark.parametrize(
    ("old", "new", "expected"),
    [
        (CLASS_SOURCE, CLASS_SOURCE.replace("return self.value", "return self.value + 1"), {"first"}),
        (CLASS_SOURCE, CLASS_SOURCE.replace("value = 1", "value = 2"), {"class", "first", "other", "legacy"}),
        (SOURCE, SOURCE.replace("def first():", "def first(value=1):"), {"module", "function"}),
        (SOURCE, SOURCE.replace("def first():\n    return VALUE\n\n", ""), {"module", "function"}),
    ],
)
def test_unit_selection_preserves_class_and_definition_dependencies(old: str, new: str, expected: set[str]) -> None:
    names = ["Box", "Box.first", "Box.other", "<module>"] if old == CLASS_SOURCE else ["<module>", "first"]
    tests = ["class", "first", "other", "legacy"] if old == CLASS_SOURCE else ["module", "function"]
    manifest = {
        "version": 2,
        "units": [f"hooks/sample.py::{name}" for name in names],
        "tests": {test: {"units": [index], "files": [], "escapes": False} for index, test in enumerate(tests)},
    }
    hit, global_input = dep_manifest.invalidated(manifest, [("hooks/sample.py", old, new)])
    assert hit == expected
    assert global_input is None


LOCAL_SOURCE = "def factory():\n    return 1\n\n\ndef other():\n    return 2\n"
LOCAL_CLASS = (
    "def factory():\n    class Local:\n        size = 1\n    return Local.size\n\n\ndef other():\n    return 2\n"
)
ONE_LINE_METHOD = "class Box:\n    def first(self): return 1\n    value = 1\n\n\ndef other():\n    return 2\n"


def unit_manifest(names: list[str], tests: list[str]) -> dict[str, Any]:
    return {
        "version": 2,
        "units": [f"hooks/sample.py::{name}" for name in names],
        "tests": {test: {"units": [index], "files": [], "escapes": False} for index, test in enumerate(tests)},
    }


@pytest.mark.feature("recorded-function-units")
@pytest.mark.parametrize(("old", "new"), [(LOCAL_SOURCE, LOCAL_CLASS), (LOCAL_CLASS, LOCAL_SOURCE)])
def test_a_class_that_appears_or_disappears_keeps_every_recorded_executor(old: str, new: str) -> None:
    manifest = unit_manifest(["factory", "other"], ["factory", "other"])
    assert dep_manifest.invalidated(manifest, [("hooks/sample.py", old, new)]) == ({"factory", "other"}, None)


@pytest.mark.feature("recorded-function-units")
def test_a_one_line_method_body_change_stays_inside_the_method() -> None:
    manifest = unit_manifest(["Box", "Box.first", "other"], ["class", "first", "other"])
    new = ONE_LINE_METHOD.replace("return 1", "return 2")
    assert dep_manifest.invalidated(manifest, [("hooks/sample.py", ONE_LINE_METHOD, new)]) == ({"first"}, None)


@pytest.mark.feature("recorded-function-units")
def test_a_function_change_listed_after_a_non_python_change_still_selects_its_callers() -> None:
    manifest = unit_manifest(["first", "second"], ["one", "other"])
    changed: list[tuple[str, str | None, str | None]] = [
        ("docs/notes.md", None, None),
        ("hooks/sample.py", SOURCE, SOURCE.replace("return VALUE", "return VALUE + 1")),
    ]
    assert dep_manifest.invalidated(manifest, changed) == ({"one"}, None)


PLANNED = "class Box:\n    value = 1\n\n\ndef configured():\n    return Box.value\n\n\ndef other(value):\n    return value + 1\n"


@pytest.mark.feature("recorded-function-units")
def test_class_statement_drift_keeps_every_recorded_executor_in_the_mutation_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "scripts").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "pyproject.toml").write_text('[tool.mutmut]\nsource_paths = ["scripts/"]\n')
    (tmp_path / "scripts/core.py").write_text(PLANNED)
    (tmp_path / "tests/conftest.py").write_text("")
    (tmp_path / "tests/test_core.py").write_text(
        "from scripts.core import configured, other\n\n\ndef test_configured():\n    pass\n\n\ndef test_other():\n    pass\n"
    )
    git(tmp_path, "init", "-b", "probe")
    git(tmp_path, "config", "user.name", "CI")
    git(tmp_path, "config", "user.email", "ci@example.invalid")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-m", "Recorded")
    commit = git(tmp_path, "rev-parse", "HEAD")
    (tmp_path / "scripts/core.py").write_text(PLANNED.replace("value = 1", "value = 2").replace("+ 1", "+ 2"))
    git(tmp_path, "commit", "-am", "Head")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("mutmut.configuration._config", None)
    manifest = {
        "commit": commit,
        "units": ["scripts/core.py::configured", "scripts/core.py::other"],
        "tests": {
            "tests/test_core.py::test_configured": {"units": [0], "escapes": False},
            "tests/test_core.py::test_other": {"units": [1], "escapes": False},
        },
    }
    selection: dict[str, list[str]] = {}
    plan.estimate(tmp_path, {"scripts/core.py": {10}}, selection, manifest)
    assert selection == {"scripts/core.py": ["tests/test_core.py::test_configured", "tests/test_core.py::test_other"]}


@pytest.mark.feature("recorded-function-units")
@pytest.mark.parametrize("seam", ["reuse", "selector"])
def test_a_class_attribute_change_keeps_functions_outside_the_class(tmp_path: Path, seam: str) -> None:
    source_text = CLASS_SOURCE + "\ndef configured():\n    return Box.value\n"
    source = tmp_path / "hooks/sample.py"
    source.parent.mkdir()
    source.write_text(source_text)
    data = CoverageData(basename=str(tmp_path / ".coverage"))
    data.set_context("tests/test_configured.py::test_value|run")
    data.add_lines({str(source): [9]})
    data.write()
    manifest = dep_manifest.build(tmp_path / ".coverage", [], tmp_path, "base", "py3.12")
    changes: list[tuple[str, str | None, str | None]] = [
        ("hooks/sample.py", source_text, source_text.replace("value = 1", "value = 2"))
    ]
    if seam == "reuse":
        hit, _ = dep_manifest.invalidated(manifest, changes)
        files = {test.partition("::")[0] for test in hit}
    else:
        files = ci_select.recorded_tests(ci_select.scoped_record(manifest, changes), ["hooks/sample.py"])
    assert files == {"tests/test_configured.py"}


@pytest.mark.feature("recorded-function-units")
@pytest.mark.parametrize(
    ("source_text", "line", "replacement", "changed"),
    [
        (SOURCE, 4, SOURCE.replace("VALUE = 1", "VALUE = 2"), True),
        (SOURCE, 4, SOURCE.replace("return 2", "return 3"), False),
        (CLASS_SOURCE, 4, CLASS_SOURCE.replace("value = 1", "value = 2"), True),
        (CLASS_SOURCE, 4, CLASS_SOURCE.replace("return 2", "return 3"), False),
        (
            CLASS_SOURCE + "\ndef configured():\n    return Box.value\n",
            9,
            CLASS_SOURCE.replace("value = 1", "value = 2") + "\ndef configured():\n    return Box.value\n",
            True,
        ),
    ],
)
def test_function_only_fingerprints_keep_module_and_class_inputs(
    tmp_path: Path, source_text: str, line: int, replacement: str, changed: bool
) -> None:
    source = tmp_path / "hooks/sample.py"
    source.parent.mkdir()
    source.write_text(source_text)
    data = CoverageData(basename=str(tmp_path / ".coverage"))
    data.set_context("tests/test_value.py::test_value|run")
    data.add_lines({str(source): [line]})
    data.write()
    manifest = dep_manifest.build(tmp_path / ".coverage", [], tmp_path, "base", "py3.12")
    tree = {"hooks/sample.py": source_text.encode(), "tests/test_value.py": b"def test_value():\n    pass\n"}
    before = expand_tests.fingerprints(manifest, tree)
    after = expand_tests.fingerprints(manifest, {**tree, "hooks/sample.py": replacement.encode()})
    assert (after != before) is changed


@pytest.mark.feature("recorded-function-units")
def test_a_recorded_body_change_uses_the_pull_request_merge_base(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert (
        selected(tmp_path, monkeypatch, capsys, SOURCE.replace("return VALUE", "return VALUE + 1"), move_base=True)
        == CALLERS
    )


@pytest.mark.feature("recorded-function-units")
@pytest.mark.parametrize("seam", ["reuse", "selector", "fingerprint"])
@pytest.mark.parametrize("captured", [True, False])
def test_a_returned_closure_keeps_its_enclosing_function_inputs(tmp_path: Path, seam: str, captured: bool) -> None:
    source_text = "def factory():\n    limit = 1\n    def value():\n        return limit\n    return value\n\nvalue = factory()\n\ndef other():\n    return 5\n"
    source = tmp_path / "hooks/sample.py"
    source.parent.mkdir()
    source.write_text(source_text)
    data = CoverageData(basename=str(tmp_path / ".coverage"))
    data.set_context("tests/test_value.py::test_value|run")
    data.add_lines({str(source): [4]})
    data.write()
    manifest = dep_manifest.build(tmp_path / ".coverage", [], tmp_path, "base", "py3.12")
    assert manifest["units"] == ["hooks/sample.py::factory.value"]
    replacement = (
        source_text.replace("limit = 1", "limit = 2") if captured else source_text.replace("return 5", "return 6")
    )
    changes: list[tuple[str, str | None, str | None]] = [("hooks/sample.py", source_text, replacement)]
    if seam == "fingerprint":
        tree = {"hooks/sample.py": source_text.encode(), "tests/test_value.py": b"def test_value():\n    pass\n"}
        before = expand_tests.fingerprints(manifest, tree)
        after = expand_tests.fingerprints(manifest, {**tree, "hooks/sample.py": replacement.encode()})
        assert (after != before) is captured
    else:
        if seam == "reuse":
            hit, _ = dep_manifest.invalidated(manifest, changes)
            files = {test.partition("::")[0] for test in hit}
        else:
            files = ci_select.recorded_tests(ci_select.scoped_record(manifest, changes), ["hooks/sample.py"])
        assert files == ({"tests/test_value.py"} if captured else set())
