import ast
import json
import subprocess
import time
import zipfile
from datetime import UTC, datetime
from pathlib import Path

import pytest

from scripts.ci_mutation import plan, runner


@pytest.mark.parametrize("tests,browser", [(["tests/test_sample.py"], "true"), ([], "false")])
def test_plan_publishes_each_file_selection_and_browser_requirement_once(tmp_path, monkeypatch, tests, browser):
    (tmp_path / "scripts").mkdir()
    (tmp_path / "tests").mkdir()
    source = "def sample(value):\n    return value + 1\n" if tests else "VALUE = 1\n"
    (tmp_path / "scripts/sample.py").write_text(source)
    (tmp_path / "tests/test_sample.py").write_text("import playwright\n")
    (tmp_path / "pyproject.toml").write_text('[tool.mutmut]\nsource_paths = ["scripts/"]\n')
    output = tmp_path / "output"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setattr("sys.argv", ["plan"])
    monkeypatch.setattr(plan, "own_bases", lambda *args: ["base"])
    monkeypatch.setattr(plan, "discover_changes", lambda *args: {"scripts/sample.py": {2}})
    calls = []

    def select(root, path):
        calls.append((root, path))
        return tests

    monkeypatch.setattr(plan, "select_tests", select)
    estimate = plan.estimate

    def direct_estimate(*args):
        args[5]["scripts/sample.py"] = ["tests/test_sample.py::test_sample"]
        return estimate(*args)

    monkeypatch.setattr(plan, "estimate", direct_estimate)
    assert plan.main() == 0
    values = dict(line.split("=", 1) for line in output.read_text().splitlines())
    assert json.loads((tmp_path / ".mutation-selection.json").read_text()) == {"scripts/sample.py": tests}
    assert json.loads((tmp_path / ".mutation-direct.json").read_text()) == {
        "scripts/sample.py": ["tests/test_sample.py", "tests/test_sample.py::test_sample"]
    }
    assert values["browser"] == browser
    assert calls == [(tmp_path, Path("scripts/sample.py"))]


@pytest.mark.parametrize("tests", [["tests/test_sample.py"], []])
def test_shard_uses_planned_tests_without_scanning_again(tmp_path, monkeypatch, tests):
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/sample.py").write_text("def sample(value):\n    return value + 1\n")
    (tmp_path / ".mutation-selection.json").write_text(json.dumps({"scripts/sample.py": tests}))

    def select(*args):
        raise AssertionError("shard repeated test selection")

    def mutate(root, work, selected, *args):
        assert selected == {"scripts/sample.py": ({2}, tests)}
        return {"scripts/sample.py": []}, ""

    monkeypatch.setattr(runner, "select_tests", select)
    monkeypatch.setattr(runner, "mutate_files", mutate)
    report = runner.run_gate(tmp_path, {"scripts/sample.py": {2}}, tmp_path / "output", 60)
    assert report["failed"] is (not tests)
    if not tests:
        assert report["not_mutated"] == [
            {"path": "scripts/sample.py", "reason": "no matching or importing test modules"}
        ]


@pytest.mark.parametrize(
    "recorded,tests,notice",
    [
        (
            True,
            ["tests/test_helper.py"],
            "Recorded coverage from dev run 7 adds the tests that executed a changed function.",
        ),
        (False, [], "No dev test dependency manifest found; tests are selected by import only."),
    ],
)
def test_plan_adds_tests_whose_recorded_coverage_reaches_a_changed_function_through_a_helper(
    tmp_path, monkeypatch, capsys, recorded, tests, notice
):
    (tmp_path / "scripts").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "scripts/core.py").write_text(
        "class Store:\n    def judge(self, value):\n        return value + 1\n\n\n"
        "def other(value):\n    return value - 1\n"
    )
    (tmp_path / "scripts/helper.py").write_text("from scripts.core import Store\n")
    (tmp_path / "tests/test_helper.py").write_text("from scripts import helper\n")
    (tmp_path / "tests/test_other.py").write_text("import json\n")
    (tmp_path / "pyproject.toml").write_text('[tool.mutmut]\nsource_paths = ["scripts/"]\n')
    manifest = {
        "units": ["scripts/core.py::Store.judge", "scripts/core.py::other", "scripts/core.py::<module>"],
        "tests": {
            "tests/test_helper.py::TestStore::test_judge": {"units": [0]},
            "tests/test_other.py::test_other": {"units": [1, 2]},
            "tests/test_gone.py::test_judge": {"units": [0]},
        },
    }
    asked = []

    def record(repository, before):
        asked.append((repository, datetime.strptime(before, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)))
        return ({"id": 7}, manifest) if recorded else None

    monkeypatch.setenv("TZ", "Asia/Tokyo")
    time.tzset()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "output"))
    monkeypatch.setattr("sys.argv", ["plan", "--repository", "owner/repo"])
    monkeypatch.setattr("mutmut.configuration._config", None)
    monkeypatch.setattr(plan, "own_bases", lambda *args: ["base"])
    monkeypatch.setattr(plan, "touches_code", lambda *args: True)
    monkeypatch.setattr(plan, "discover_changes", lambda *args: {"scripts/core.py": {3}})
    monkeypatch.setattr(plan, "find_record", record)
    try:
        if tests:
            assert plan.main() == 0
        else:
            with pytest.raises(SystemExit, match="scripts/core.py: not mutated, no matching or importing test modules"):
                plan.main()
    finally:
        monkeypatch.undo()
        time.tzset()
    [(repository, before)] = asked
    assert repository == "owner/repo"
    assert abs((datetime.now(UTC) - before).total_seconds()) < 120
    assert notice in capsys.readouterr().out.splitlines()
    if tests:
        assert json.loads((tmp_path / ".mutation-selection.json").read_text()) == {"scripts/core.py": tests}


@pytest.mark.parametrize(
    "failures, error",
    [
        (1, subprocess.CalledProcessError(1, ["gh"], stderr=b"gh: Server Error (HTTP 502)\n")),
        (2, subprocess.CalledProcessError(1, ["gh"], stderr=b"gh: Server Error (HTTP 502)\n")),
        (2, subprocess.TimeoutExpired(["gh"], 60)),
        (2, zipfile.BadZipFile("File is not a zip file")),
        (2, json.JSONDecodeError("Expecting value", "", 0)),
        (2, KeyError("There is no item named 'manifest.json' in the archive")),
    ],
)
def test_plan_retries_an_unreadable_record_once_then_selects_every_test(tmp_path, monkeypatch, capsys, failures, error):
    (tmp_path / "scripts").mkdir()
    (tmp_path / "tests/nested").mkdir(parents=True)
    (tmp_path / "scripts/core.py").write_text("def judge(value):\n    return value + 1\n")
    (tmp_path / "tests/test_helper.py").write_text("import json\n")
    (tmp_path / "tests/test_core.py").write_text("from scripts.core import judge\n")
    (tmp_path / "tests/nested/test_deep.py").write_text("import os\n")
    (tmp_path / "tests/helpers.py").write_text("import os\n")
    (tmp_path / "pyproject.toml").write_text('[tool.mutmut]\nsource_paths = ["scripts/"]\n')
    manifest = {
        "units": ["scripts/core.py::judge"],
        "tests": {"tests/test_helper.py::test_judge": {"units": [0]}},
    }
    calls, pauses = [], []

    def record(repository, before):
        calls.append((repository, before))
        if len(calls) <= failures:
            raise error
        return {"id": 7}, manifest

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "output"))
    monkeypatch.setattr("sys.argv", ["plan", "--repository", "owner/repo"])
    monkeypatch.setattr("mutmut.configuration._config", None)
    monkeypatch.setattr(plan, "own_bases", lambda *args: ["base"])
    monkeypatch.setattr(plan, "touches_code", lambda *args: True)
    monkeypatch.setattr(plan, "discover_changes", lambda *args: {"scripts/core.py": {2}})
    monkeypatch.setattr(plan, "find_record", record)
    monkeypatch.setattr(plan.time, "sleep", pauses.append)
    assert plan.main() == 0
    assert [repository for repository, _ in calls] == ["owner/repo", "owner/repo"]
    assert calls[0][1] == calls[1][1]
    assert pauses == [plan.RECORD_RETRY_SECONDS]
    selected = json.loads((tmp_path / ".mutation-selection.json").read_text())["scripts/core.py"]
    out = capsys.readouterr().out
    reason = plan.record_failure(error)
    assert f"Reading the recorded dev coverage failed on attempt 1: {reason}" in out
    if failures == 1:
        assert selected == ["tests/test_core.py", "tests/test_helper.py"]
        assert "Recorded coverage from dev run 7 adds the tests that executed a changed function." in out
        assert "selection fallback" not in out
    else:
        assert selected == ["tests/nested/test_deep.py", "tests/test_core.py", "tests/test_helper.py"]
        assert f"Reading the recorded dev coverage failed on attempt 2: {reason}" in out
        assert (
            "::warning title=Mutation selection fallback::The recorded dev coverage could not be read, so every"
            f" test module is selected for each changed file: {reason}"
        ) in out.splitlines()


def test_record_failure_names_the_gh_error_text():
    error = subprocess.CalledProcessError(1, ["gh"], stderr=b"gh: Server Error (HTTP 502)\n")
    assert plan.record_failure(error) == "CalledProcessError: gh: Server Error (HTTP 502)"
    assert plan.record_failure(zipfile.BadZipFile("File is not a zip file")) == "BadZipFile: File is not a zip file"
    assert plan.record_failure(KeyError("manifest.json")) == "KeyError: 'manifest.json'"
    garbled = subprocess.CalledProcessError(1, ["gh"], stderr=b"gh: bad \xff byte\n")
    assert plan.record_failure(garbled) == "CalledProcessError: gh: bad � byte"


def test_every_test_selection_holds_only_test_modules_and_each_one_a_source_selects():
    root = Path(__file__).resolve().parent.parent
    everything = plan.every_test(root)
    assert set(everything) >= {
        path for source in ("scripts/ci_mutation/plan.py",) for path in plan.select_tests(root, Path(source))
    }
    assert all(Path(path).name.startswith("test_") for path in everything)


def test_every_test_selection_passes_the_planner_contracts_on_this_tree():
    root = Path(__file__).resolve().parent.parent
    plan.validate_tests(root, plan.every_test(root))


def test_refine_grades_the_planned_selection_without_selecting_again(tmp_path, monkeypatch):
    from scripts.ci_mutation import measured

    (tmp_path / "stats").mkdir()
    (tmp_path / ".mutation-selection.json").write_text(
        json.dumps({"scripts/sample.py": ["tests/test_helper.py"], "scripts/unreached.py": []})
    )
    refined = []

    def select(*args):
        raise AssertionError("refine repeated test selection")

    def refine(root, selected, stats):
        refined.append(selected)
        return {
            "shards": 1,
            "estimated_worker_seconds": 0.0,
            "assignments": {},
            "shard_worker_seconds": [0.0],
            "workers": 3,
        }

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    monkeypatch.setattr("sys.argv", ["measured", "--bases", "base", "--stats", str(tmp_path / "stats")])
    monkeypatch.setattr(
        measured, "discover_changes", lambda *args: {"scripts/sample.py": {2}, "scripts/unreached.py": {1}}
    )
    monkeypatch.setattr(measured, "select_tests", select)
    monkeypatch.setattr(measured, "refine_plan", refine)
    monkeypatch.setattr(measured.subprocess, "check_output", lambda *args, **kwargs: "head\n")
    assert measured.main() == 0
    assert refined == [{"scripts/sample.py": ({2}, ["tests/test_helper.py"])}]


GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@t"]


def _commit(root, message):
    subprocess.run([*GIT, "-C", str(root), "add", "."], check=True)
    subprocess.run([*GIT, "-C", str(root), "commit", "-q", "-m", message], check=True)
    return subprocess.check_output([*GIT, "-C", str(root), "rev-parse", "HEAD"], text=True).strip()


def _recorded_project(tmp_path, monkeypatch):
    (tmp_path / "scripts").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "pyproject.toml").write_text('[tool.mutmut]\nsource_paths = ["scripts/"]\n')
    (tmp_path / "scripts/core.py").write_text(
        "def f(value):\n    return value + 1\n\n\ndef g(value):\n    return value - 1\n"
    )
    (tmp_path / "tests/test_core.py").write_text(
        "from scripts.core import f, g\n\n\n"
        + "".join(f"def {name}():\n    pass\n\n\n" for name in ("test_f", "test_g", "test_other"))
        + "class TestSpawn:\n    def test_child(self):\n        pass\n"
    )
    (tmp_path / "tests/test_edited.py").write_text("from scripts.core import g\n")
    (tmp_path / "tests/conftest.py").write_text("")
    subprocess.run([*GIT, "-C", str(tmp_path), "init", "-q"], check=True)
    commit = _commit(tmp_path, "recorded")
    (tmp_path / "tests/test_fresh.py").write_text("from scripts.core import g\n\n\ndef test_fresh():\n    pass\n")
    (tmp_path / "tests/test_edited.py").write_text("from scripts.core import g\n\n\ndef test_new():\n    pass\n")
    _commit(tmp_path, "head")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("mutmut.configuration._config", None)
    return {
        "commit": commit,
        "units": ["scripts/core.py::f", "scripts/core.py::g", "scripts/core.py::<module>"],
        "tests": {
            "tests/test_core.py::test_f": {"units": [0, 2], "escapes": False},
            "tests/test_core.py::test_g[1]": {"units": [1, 2], "escapes": False},
            "tests/test_core.py::test_g[2]@port": {"units": [1, 2], "escapes": False},
            "tests/test_core.py::TestSpawn::test_child": {"units": [2], "escapes": True},
            "tests/test_core.py::test_other": {"units": [2], "escapes": False},
            "tests/test_edited.py::test_old": {"units": [0, 2], "escapes": False},
        },
    }


NARROWED = ["tests/test_core.py::test_g", "tests/test_edited.py", "tests/test_fresh.py"]
WHOLE = ["tests/test_core.py", "tests/test_edited.py", "tests/test_fresh.py"]


@pytest.mark.parametrize("line", [5, 6])
def test_a_changed_line_selects_only_the_tests_whose_recorded_coverage_reaches_it(tmp_path, monkeypatch, line):
    manifest = _recorded_project(tmp_path, monkeypatch)
    selection = {}
    _, _, tests = plan.estimate(tmp_path, {"scripts/core.py": {line}}, selection, manifest)
    assert selection == {"scripts/core.py": NARROWED}
    assert tests == NARROWED


def _line_project(tmp_path, monkeypatch, mode):
    from coverage import CoverageData

    from scripts.dep_manifest import build

    _recorded_project(tmp_path, monkeypatch)
    source = "def f(value):\n    if value:\n        return value + 1\n    return value - 1\n"
    if mode == "repeated":
        source = "def f(value):\n    if value:\n        value += 1\n" + "    pass\n" * 300
    elif mode in {"constant", "dropped"}:
        source += "\n\nclass Config:\n    SETTING = 1\n    OTHER = 2\n"
    elif mode == "rebound":
        source += "\nSETTING = 1\n"
    elif mode == "decorator":
        source += "\n\n@staticmethod\ndef h():\n    pass\n"
    (tmp_path / "scripts/core.py").write_text(source)
    (tmp_path / "scripts/helper.py").write_text("from scripts.core import f\n")
    (tmp_path / "scripts/aaa.py").write_text("def other():\n    return 1\n")
    (tmp_path / "scripts/settings.json").write_text("{}")
    (tmp_path / "tests/test_helper.py").write_text("from scripts.helper import f\n\ndef test_helper():\n    pass\n")
    commit = _commit(tmp_path, "shared function")
    data = CoverageData(basename=str(tmp_path / ".coverage"))
    for test, lines in (
        ("tests/test_core.py::test_f", [2, 3]),
        ("tests/test_core.py::test_g[1]", [2, 4]),
        ("tests/test_core.py::test_other", [2, 3]),
        ("tests/test_core.py::TestSpawn::test_child", [2, 3]),
        ("tests/test_helper.py::test_helper", [2, 4]),
    ):
        if mode == "repeated":
            lines = [2, *range(4, 304)]
            if test.endswith(("test_f", "test_helper")):
                lines.append(3)
        data.set_context(f"{test}|run")
        path = (
            "scripts/aaa.py"
            if mode in {"separate", "deleted", "dependency"} and test.endswith("test_other")
            else "scripts/core.py"
        )
        data.add_lines({str(tmp_path / path): lines if path.endswith("core.py") else [2]})
    data.write()
    manifest = build(tmp_path / ".coverage", [], tmp_path, commit, "test")
    return manifest, source


def _line_contexts(tmp_path, manifest, mode):
    if mode == "legacy":
        del manifest["lines"]
    elif mode == "missing":
        del manifest["lines"]["tests/test_core.py::test_other"]
    elif mode == "parameter":
        manifest["tests"]["tests/test_core.py::test_g[2]"] = {"units": [], "files": [], "escapes": False}
    if mode == "data":
        manifest["tests"]["tests/test_core.py::test_other"]["files"] = ["scripts/settings.json"]
        (tmp_path / "scripts/settings.json").write_text('{"changed": true}')
    if mode == "separate":
        del manifest["tests"]["tests/test_core.py::test_other"]["files"]
    if mode == "new":
        (tmp_path / "scripts/fresh.py").write_text("def fresh():\n    return 1\n")
    elif mode == "deleted":
        (tmp_path / "scripts/aaa.py").unlink()
    elif mode == "dependency":
        (tmp_path / "scripts/aaa.py").write_text("def other():\n    return 2\n")


LINE_EDITS = {
    "constant": ("SETTING = 1", "SETTING = 2"),
    "decorator": ("@staticmethod", "@classmethod"),
    "dropped": ("    SETTING = 1\n", ""),
    "header": ("def f(value)", "def f(value=1)"),
    "rebound": ("SETTING = 1", "SETTING = 2"),
    "inserted": ("    return value - 2", "    value += 1\n    return value - 2"),
}


@pytest.mark.parametrize("shift", [0, 2])
@pytest.mark.parametrize(
    "mode",
    [
        "line",
        "legacy",
        "missing",
        "inserted",
        "header",
        "parameter",
        "drift",
        "separate",
        "data",
        "module",
        "constant",
        "dropped",
        "rebound",
        "decorator",
        "new",
        "deleted",
        "trailing",
        "dependency",
        "repeated",
    ],
)
def test_statistics_select_only_contexts_executing_the_edited_branch(tmp_path, monkeypatch, shift, mode):
    manifest, source = _line_project(tmp_path, monkeypatch, mode)
    _line_contexts(tmp_path, manifest, mode)
    new = source.replace("value - 1", "value - 2")
    if mode == "drift":
        new = source.replace("value + 1", "value + 2")
    elif mode == "module":
        new = source + "\nSETTING = 1\n"
    elif mode == "trailing":
        new = source + "\n"
    elif mode == "repeated":
        new = source.replace("value += 1", "value += 2")
    if mode in LINE_EDITS:
        new = new.replace(*LINE_EDITS[mode])
    (tmp_path / "scripts/core.py").write_text("\n" * shift + new)
    _commit(tmp_path, "edited branch")
    selection = {}
    line = 3 if mode == "repeated" else 4
    plan.estimate(tmp_path, {"scripts/core.py": {line + shift}}, selection, manifest)
    expected = ["tests/test_core.py::test_g"]
    if mode in {"legacy", "inserted", "header", "decorator", "rebound", "drift"}:
        expected = [
            f"tests/test_core.py::{name}" for name in ("TestSpawn::test_child", "test_f", "test_g", "test_other")
        ]
    elif mode in {"missing", "parameter"}:
        expected = ["tests/test_core.py"]
    elif mode in {"data", "deleted", "dependency"}:
        expected.append("tests/test_core.py::test_other")
    elif mode == "repeated":
        expected = ["tests/test_core.py::test_f"]
    assert selection["scripts/core.py"] == [
        *expected,
        "tests/test_edited.py",
        "tests/test_fresh.py",
        "tests/test_helper.py::test_helper",
    ]


@pytest.mark.feature("mutation-plan-narrows-past-shared-inputs")
@pytest.mark.parametrize(
    "path",
    [
        "pyproject.toml",
        ".github/test-requirements.lock",
        ".github/workflows/test.yml",
        ".github/coverage/report.py",
        "tests/conftest.py",
        "tests/__init__.py",
    ],
)
def test_a_shared_input_edit_traces_only_covering_tests_and_the_files_the_record_does_not_know(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    manifest, source = _line_project(tmp_path, monkeypatch, "line")
    (tmp_path / "scripts/core.py").write_text(source.replace("value - 1", "value - 2"))
    target = tmp_path / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text((target.read_text() if target.is_file() else "") + "\n# edited\n")
    _commit(tmp_path, "edited branch beside a shared input")
    selection: dict[str, list[str]] = {}
    plan.estimate(tmp_path, {"scripts/core.py": {4}}, selection, manifest)
    assert selection == {
        "scripts/core.py": [
            "tests/test_core.py::test_g",
            "tests/test_edited.py",
            "tests/test_fresh.py",
            "tests/test_helper.py::test_helper",
        ]
    }


@pytest.mark.feature("mutation-plan-narrows-past-shared-inputs")
@pytest.mark.parametrize("edited", ["tests/test_core.py", "tests/helpers.py"])
def test_a_changed_test_file_or_its_changed_helper_stays_whole_beside_a_shared_input_edit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, edited: str
) -> None:
    manifest, source = _line_project(tmp_path, monkeypatch, "line")
    core = tmp_path / "tests/test_core.py"
    core.write_text("from tests.helpers import H\n" + core.read_text())
    (tmp_path / "tests/helpers.py").write_text("H = 1\n")
    (tmp_path / "scripts/uses.py").write_text("from tests.helpers import H\n")
    (tmp_path / "tests/test_helper.py").write_text(
        "from scripts.helper import f\nfrom scripts import uses\n\ndef test_helper():\n    pass\n"
    )
    manifest["commit"] = _commit(tmp_path, "recorded helpers")
    (tmp_path / "scripts/core.py").write_text(source.replace("value - 1", "value - 2"))
    (tmp_path / "pyproject.toml").write_text((tmp_path / "pyproject.toml").read_text() + "\n# edited\n")
    (tmp_path / edited).write_text((tmp_path / edited).read_text() + "\n# edited\n")
    _commit(tmp_path, "edited branch beside a shared input")
    selection: dict[str, list[str]] = {}
    plan.estimate(tmp_path, {"scripts/core.py": {4}}, selection, manifest)
    assert selection["scripts/core.py"] == [
        "tests/test_core.py",
        "tests/test_edited.py",
        "tests/test_fresh.py",
        "tests/test_helper.py::test_helper",
    ]


@pytest.mark.feature("mutation-plan-narrows-past-shared-inputs")
def test_a_changed_helper_the_root_conftest_loads_keeps_whole_only_the_test_files_that_import_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest, source = _line_project(tmp_path, monkeypatch, "line")
    (tmp_path / "tests/guard.py").write_text("G = 1\n")
    (tmp_path / "tests/conftest.py").write_text("from tests.guard import G\n")
    (tmp_path / "tests/double.py").write_text("from tests.guard import G\n")
    for name, helper in (("test_core", "guard"), ("test_helper", "double")):
        path = tmp_path / f"tests/{name}.py"
        path.write_text(f"from tests import {helper}\n" + path.read_text())
    manifest["commit"] = _commit(tmp_path, "recorded helpers")
    (tmp_path / "scripts/core.py").write_text(source.replace("value - 1", "value - 2"))
    (tmp_path / "tests/guard.py").write_text("G = 2\n")
    _commit(tmp_path, "edited branch beside a shared helper")
    selection: dict[str, list[str]] = {}
    plan.estimate(tmp_path, {"scripts/core.py": {4}}, selection, manifest)
    assert selection["scripts/core.py"] == [
        "tests/test_core.py",
        "tests/test_edited.py",
        "tests/test_fresh.py",
        "tests/test_helper.py::test_helper",
    ]


@pytest.mark.parametrize("shift", [0, 2])
def test_the_plan_names_the_tests_whose_recorded_lines_reach_each_changed_line(tmp_path, monkeypatch, shift):
    manifest, source = _line_project(tmp_path, monkeypatch, "line")
    (tmp_path / "scripts/core.py").write_text("\n" * shift + source.replace("value - 1", "value - 2"))
    _commit(tmp_path, "edited branch")
    del manifest["lines"]["tests/test_core.py::test_other"]["scripts/core.py"]
    direct = {}
    plan.estimate(tmp_path, {"scripts/core.py": {4 + shift}}, {}, manifest, direct=direct)
    assert direct == {"scripts/core.py": ["tests/test_core.py::test_g", "tests/test_helper.py::test_helper"]}
    direct = {}
    del manifest["lines"]
    plan.estimate(tmp_path, {"scripts/core.py": {4 + shift}}, {}, manifest, direct=direct)
    assert direct == {}


def test_the_plan_names_direct_tests_when_the_record_drifted_past_its_narrowing(tmp_path, monkeypatch):
    manifest, source = _line_project(tmp_path, monkeypatch, "line")
    (tmp_path / "scripts/core.py").write_text(source.replace("value - 1", "value - 2"))
    _commit(tmp_path, "edited branch")
    del manifest["lines"]["tests/test_core.py::test_other"]["scripts/core.py"]
    monkeypatch.setattr(plan, "record_drift", lambda *args: None)
    changes = {"scripts/core.py": {4}}
    direct = {}
    plan.estimate(tmp_path, changes, {}, manifest, direct=direct)
    assert direct == {}
    assert plan.recorded_direct(tmp_path, manifest, changes) == {
        "scripts/core.py": ["tests/test_core.py::test_g", "tests/test_helper.py::test_helper"]
    }
    assert plan.recorded_direct(tmp_path, None, changes) == {}
    assert plan.recorded_direct(tmp_path, {**manifest, "commit": None}, changes) == {}
    assert (
        plan.recorded_direct(tmp_path, {key: value for key, value in manifest.items() if key != "lines"}, changes) == {}
    )


def test_the_plan_publishes_direct_tests_the_estimate_left_unnamed(tmp_path, monkeypatch):
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/sample.py").write_text("def sample(value):\n    return value + 1\n")
    (tmp_path / "pyproject.toml").write_text('[tool.mutmut]\nsource_paths = ["scripts/"]\n')
    manifest = {"commit": "recorded", "lines": {}}
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "output"))
    monkeypatch.setattr("sys.argv", ["plan", "--repository", "owner/repo"])
    monkeypatch.setattr(plan, "own_bases", lambda *args: ["base"])
    monkeypatch.setattr(plan, "touches_code", lambda *args: True)
    monkeypatch.setattr(plan, "discover_changes", lambda *args: {"scripts/sample.py": {2}})
    monkeypatch.setattr(plan, "select_tests", lambda *args: ["tests/test_sample.py"])
    monkeypatch.setattr(plan, "read_record", lambda repository: (({"id": 7}, manifest), ""))
    monkeypatch.setattr(plan, "estimate", lambda *args: (0.0, 0, []))
    calls = []

    def recorded(root, manifest, changes):
        calls.append((root, manifest, changes))
        return {"scripts/sample.py": ["tests/test_sample.py::test_sample"]}

    monkeypatch.setattr(plan, "recorded_direct", recorded)
    assert plan.main() == 0
    assert json.loads((tmp_path / ".mutation-direct.json").read_text()) == {
        "scripts/sample.py": ["tests/test_sample.py::test_sample"]
    }
    assert calls == [(tmp_path, manifest, {"scripts/sample.py": {2}})]


@pytest.mark.feature("mutation-file-without-mutants-traces-nothing")
@pytest.mark.parametrize("kept", ["false", "true"])
def test_a_changed_file_without_mutants_brings_no_test_and_counts_as_graded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kept: str
) -> None:
    (tmp_path / "scripts").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "pyproject.toml").write_text('[tool.mutmut]\nsource_paths = ["scripts/"]\n')
    changes = {"scripts/table.py": {1}, "scripts/work.py": {2}}
    (tmp_path / "scripts/table.py").write_text('NAMES = {"a": 1}\n\n\ndef read(name):\n    return NAMES[name]\n')
    (tmp_path / "scripts/work.py").write_text("def work(value):\n    return value + 1\n")
    for name in ("table", "work"):
        (tmp_path / f"tests/test_{name}.py").write_text(f"import scripts.{name}\n\n\ndef test_it():\n    pass\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "output"))
    monkeypatch.setenv("MUTATION_KEPT", kept)
    monkeypatch.setattr("mutmut.configuration._config", None)
    monkeypatch.setattr("sys.argv", ["plan", "--repository", "owner/repo"])
    monkeypatch.setattr(plan, "own_bases", lambda *args: ["base"])
    monkeypatch.setattr(plan, "touches_code", lambda *args: True)
    monkeypatch.setattr(plan, "discover_changes", lambda *args: changes)
    monkeypatch.setattr(plan, "read_record", lambda repository: (None, ""))
    monkeypatch.setattr(plan.kept, "load", lambda *args: {})
    monkeypatch.setattr(plan.kept, "keys", lambda root, mutable, selection: dict.fromkeys(mutable, "key"))
    assert plan.main() == 0
    assert json.loads((tmp_path / ".mutation-selection.json").read_text()) == {
        "scripts/table.py": [],
        "scripts/work.py": ["tests/test_work.py"],
    }
    traced = []

    def mutate(root, work, selected, *rest):
        traced.extend(selected)
        return {path: [] for path in selected}, ""

    monkeypatch.setattr(runner, "mutate_files", mutate)
    report = runner.run_gate(tmp_path, changes, tmp_path / "gate", 60)
    assert traced == ["scripts/work.py"]
    assert report["not_mutated"] == []
    assert {entry["path"] for entry in report["files"]} == set(changes)


@pytest.mark.feature("mutation-file-without-mutants-traces-nothing")
def test_a_changed_file_with_mutants_and_no_planned_test_is_named_as_not_graded(tmp_path: Path) -> None:
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/work.py").write_text("def work(value):\n    return value + 1\n")
    (tmp_path / ".mutation-selection.json").write_text('{"scripts/work.py": []}')
    report = runner.run_gate(tmp_path, {"scripts/work.py": {2}}, tmp_path / "gate", 60)
    assert report["not_mutated"] == [
        {"path": "scripts/work.py", "reason": "no matching or importing test modules"},
    ]


def test_a_changed_file_without_recorded_direct_tests_names_the_test_modules_importing_it(tmp_path):
    (tmp_path / "scripts").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_steps.py").write_text("from scripts import steps\n")
    (tmp_path / "tests/helper.py").write_text("from scripts import steps\n")
    (tmp_path / "tests/test_tick.py").write_text("from tests import helper\n")
    changes = {"scripts/steps.py": {1}, "scripts/tick.py": {2}}
    direct = {"scripts/steps.py": [], "scripts/tick.py": ["tests/test_tick.py::test_run"]}
    assert plan.first_tests(tmp_path, changes, direct) == {
        "scripts/steps.py": ["tests/test_steps.py"],
        "scripts/tick.py": ["tests/test_tick.py", "tests/test_tick.py::test_run"],
    }
    assert plan.first_tests(tmp_path, {"scripts/steps.py": {1}}, {}) == {"scripts/steps.py": ["tests/test_steps.py"]}


@pytest.mark.feature("mutation-first-tests-keeps-new-importers")
def test_a_new_test_module_importing_a_file_with_a_recorded_direct_entry_is_added(tmp_path):
    (tmp_path / "scripts").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_core.py").write_text("from scripts import core\n")
    (tmp_path / "tests/test_fresh.py").write_text("from scripts import core\n")
    changes = {"scripts/core.py": {1}}
    direct = {"scripts/core.py": ["tests/test_core.py::test_g"]}
    known = {"tests/test_core.py::test_g"}
    assert plan.first_tests(tmp_path, changes, direct, known) == {
        "scripts/core.py": ["tests/test_core.py::test_g", "tests/test_fresh.py"]
    }


@pytest.mark.feature("mutation-first-tests-keeps-new-importers")
def test_a_test_module_the_manifest_already_names_is_not_added_or_promoted(tmp_path):
    (tmp_path / "scripts").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_core.py").write_text("from scripts import core\n")
    (tmp_path / "tests/test_fresh.py").write_text("from scripts import core\n")
    (tmp_path / "tests/test_broad.py").write_text("from scripts import core\n")
    changes = {"scripts/core.py": {1}}
    direct = {"scripts/core.py": ["tests/test_core.py::test_g"]}
    known = {"tests/test_core.py::test_g", "tests/test_broad.py::test_b"}
    assert plan.first_tests(tmp_path, changes, direct, known) == {
        "scripts/core.py": ["tests/test_core.py::test_g", "tests/test_fresh.py"]
    }


@pytest.mark.feature("mutation-first-tests-keeps-new-importers")
def test_first_tests_excludes_a_module_reaching_the_changed_file_only_through_a_helper(tmp_path):
    (tmp_path / "scripts").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_core.py").write_text("from scripts import core\n")
    (tmp_path / "tests/helper.py").write_text("from scripts import core\n")
    (tmp_path / "tests/test_chain.py").write_text("from tests import helper\n")
    changes = {"scripts/core.py": {1}}
    direct = {"scripts/core.py": ["tests/test_core.py::test_g"]}
    assert plan.first_tests(tmp_path, changes, direct) == {
        "scripts/core.py": ["tests/test_core.py", "tests/test_core.py::test_g"]
    }


@pytest.mark.feature("mutation-first-tests-keeps-new-importers")
def test_planned_excludes_from_added_a_test_module_the_manifest_tests_index_already_names(tmp_path, monkeypatch):
    (tmp_path / "scripts").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "scripts/payload.py").write_text("def f(value):\n    return value + 1\n")
    (tmp_path / "tests/test_wide.py").write_text("from scripts import payload\n")
    manifest = {"commit": "recorded", "lines": {}, "tests": {"tests/test_wide.py::test_it": {}}}
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "output"))
    monkeypatch.setattr("sys.argv", ["plan", "--repository", "owner/repo"])
    monkeypatch.setattr(plan, "own_bases", lambda *args: ["base"])
    monkeypatch.setattr(plan, "touches_code", lambda *args: True)
    monkeypatch.setattr(plan, "discover_changes", lambda *args: {"scripts/payload.py": {2}})
    monkeypatch.setattr(plan, "select_tests", lambda *args: [])
    monkeypatch.setattr(plan, "read_record", lambda repository: (({"id": 7}, manifest), ""))
    monkeypatch.setattr(plan, "estimate", lambda *args: (0.0, 0, []))
    monkeypatch.setattr(
        plan,
        "recorded_direct",
        lambda root, manifest, changes: {"scripts/payload.py": ["tests/test_other.py::test_g"]},
    )
    assert plan.main() == 0
    assert json.loads((tmp_path / ".mutation-direct.json").read_text()) == {
        "scripts/payload.py": ["tests/test_other.py::test_g"]
    }


def planned_first_tests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, files: dict[str, str], tests: list[str], recorded: list[str]
) -> list[str]:
    for name, text in {"scripts/payload.py": "def f(value):\n    return value + 1\n", **files}.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    manifest = {"commit": "recorded", "lines": {}, "tests": {test: {} for test in tests}}
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "output"))
    monkeypatch.setattr("sys.argv", ["plan", "--repository", "owner/repo"])
    monkeypatch.setattr(plan, "own_bases", lambda *args: ["base"])
    monkeypatch.setattr(plan, "touches_code", lambda *args: True)
    monkeypatch.setattr(plan, "discover_changes", lambda *args: {"scripts/payload.py": {2}})
    monkeypatch.setattr(plan, "read_record", lambda repository: (({"id": 7}, manifest), ""))
    monkeypatch.setattr(plan, "estimate", lambda *args: (0.0, 0, []))
    monkeypatch.setattr(plan, "recorded_direct", lambda root, manifest, changes: {"scripts/payload.py": recorded})
    assert plan.main() == 0
    return json.loads((tmp_path / ".mutation-direct.json").read_text())["scripts/payload.py"]


@pytest.mark.feature("mutation-first-tests-keeps-new-cases")
def test_a_listed_module_whose_cases_are_all_recorded_adds_nothing_and_keeps_the_recorded_ids(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = {
        "tests/test_wide.py": "from scripts import payload\n\n\ndef test_spread(): ...\n\n\ndef test_flat(): ...\n"
    }
    tests = [
        "tests/test_wide.py::test_spread[1]",
        "tests/test_wide.py::test_spread[2]",
        "tests/test_wide.py::test_flat",
    ]
    recorded = ["tests/test_other.py::test_g", "tests/test_wide.py::test_flat"]
    assert planned_first_tests(tmp_path, monkeypatch, files, tests, recorded) == recorded


@pytest.mark.feature("mutation-first-tests-keeps-new-cases")
def test_a_case_added_to_a_listed_module_importing_the_file_reaches_first_tests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = {
        "tests/test_payload.py": (
            "from scripts import payload\n\n\nclass TestPayload:\n    def test_kept(self): ...\n\n"
            "    def test_added(self): ...\n"
        )
    }
    recorded = ["tests/test_payload.py::TestPayload::test_kept"]
    assert planned_first_tests(tmp_path, monkeypatch, files, recorded, recorded) == [
        "tests/test_payload.py::TestPayload::test_added",
        "tests/test_payload.py::TestPayload::test_kept",
    ]


@pytest.mark.feature("mutation-first-tests-keeps-new-cases")
def test_a_case_added_to_a_listed_module_reaching_the_file_through_another_test_module_reaches_first_tests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = {
        "tests/test_queue.py": "from scripts import payload\n\n\ndef test_queue(): ...\n",
        "tests/test_close.py": (
            "from tests.test_queue import payload\n\n\ndef test_closed(): ...\n\n\ndef test_merged(): ...\n"
        ),
    }
    tests = ["tests/test_queue.py::test_queue", "tests/test_close.py::test_closed", "tests/test_tick.py::test_pass"]
    assert planned_first_tests(tmp_path, monkeypatch, files, tests, ["tests/test_tick.py::test_pass"]) == [
        "tests/test_close.py::test_merged",
        "tests/test_tick.py::test_pass",
    ]


def test_a_changed_signature_adds_only_the_tests_reaching_its_function(tmp_path, monkeypatch):
    from coverage import CoverageData

    from scripts.dep_manifest import build

    _recorded_project(tmp_path, monkeypatch)
    source = (
        "def f(value):\n    return value + 1\n\n\n"
        "def g(value):\n    if value:\n        return value + 1\n    return value - 1\n"
    )
    (tmp_path / "scripts/core.py").write_text(source)
    commit = _commit(tmp_path, "two functions")
    data = CoverageData(basename=str(tmp_path / ".coverage"))
    for test, lines in (
        ("tests/test_core.py::test_f", [2]),
        ("tests/test_core.py::test_g", [6, 8]),
        ("tests/test_core.py::test_other", [6, 7]),
        ("tests/test_core.py::TestSpawn::test_child", [6, 7]),
    ):
        data.set_context(f"{test}|run")
        data.add_lines({str(tmp_path / "scripts/core.py"): lines})
    data.write()
    manifest = build(tmp_path / ".coverage", [], tmp_path, commit, "test")
    (tmp_path / "scripts/core.py").write_text(
        source.replace("def f(value)", "def f(value=1)").replace("value - 1", "value - 2")
    )
    _commit(tmp_path, "edited signature")
    selection = {}
    plan.estimate(tmp_path, {"scripts/core.py": {8}}, selection, manifest)
    assert selection["scripts/core.py"] == [
        "tests/test_core.py::test_f",
        "tests/test_core.py::test_g",
        "tests/test_edited.py",
        "tests/test_fresh.py",
    ]


def test_a_changed_nested_signature_adds_the_tests_reaching_the_nested_function(tmp_path, monkeypatch):
    from coverage import CoverageData

    from scripts.dep_manifest import build

    _recorded_project(tmp_path, monkeypatch)
    source = (
        "def outer(value):\n    def inner(\n        item,\n    ):\n        return item + 1\n\n"
        "    if value:\n        return inner(value)\n    return value\n"
    )
    (tmp_path / "scripts/core.py").write_text(source)
    commit = _commit(tmp_path, "nested function")
    data = CoverageData(basename=str(tmp_path / ".coverage"))
    for test, lines in (
        ("tests/test_core.py::test_f", [2, 5, 7, 8]),
        ("tests/test_core.py::test_g", [2, 7, 9]),
        ("tests/test_core.py::test_other", [2, 7, 9]),
        ("tests/test_core.py::TestSpawn::test_child", [2, 7, 9]),
    ):
        data.set_context(f"{test}|run")
        data.add_lines({str(tmp_path / "scripts/core.py"): lines})
    data.write()
    manifest = build(tmp_path / ".coverage", [], tmp_path, commit, "test")
    (tmp_path / "scripts/core.py").write_text(source.replace("        item,", "        item=1,"))
    _commit(tmp_path, "edited nested signature")
    selection = {}
    plan.estimate(tmp_path, {"scripts/core.py": {3}}, selection, manifest)
    assert selection["scripts/core.py"] == [
        "tests/test_core.py::test_f",
        "tests/test_edited.py",
        "tests/test_fresh.py",
    ]


@pytest.mark.parametrize(
    ("mode", "line", "expected"),
    [
        ("import", 12, ["tests/test_core.py::test_g"]),
        ("constant", 12, ["tests/test_core.py::test_g"]),
        ("from", 11, ["tests/test_core.py::test_g"]),
        (
            "rebound",
            11,
            [
                "tests/test_core.py::TestSpawn::test_child",
                "tests/test_core.py::test_f",
                "tests/test_core.py::test_g",
                "tests/test_core.py::test_other",
            ],
        ),
    ],
)
def test_a_module_edit_that_only_binds_new_names_keeps_the_selection_narrow(
    tmp_path, monkeypatch, mode, line, expected
):
    from coverage import CoverageData

    from scripts.dep_manifest import build

    _recorded_project(tmp_path, monkeypatch)
    source = (
        "from os import path\n\n\n"
        "def f(value):\n    return value + 1\n\n\n"
        "def g(value):\n    if value:\n        return value + 1\n    return value - 1\n"
    )
    (tmp_path / "scripts/core.py").write_text(source)
    commit = _commit(tmp_path, "two functions")
    data = CoverageData(basename=str(tmp_path / ".coverage"))
    for test, lines in (
        ("tests/test_core.py::test_f", [5]),
        ("tests/test_core.py::test_g", [9, 11]),
        ("tests/test_core.py::test_other", [9, 10]),
        ("tests/test_core.py::TestSpawn::test_child", [9, 10]),
    ):
        data.set_context(f"{test}|run")
        data.add_lines({str(tmp_path / "scripts/core.py"): lines})
    data.write()
    manifest = build(tmp_path / ".coverage", [], tmp_path, commit, "test")
    edited = {
        "import": source.replace("from os import path\n", "from os import path\nimport json\n"),
        "constant": source.replace("from os import path\n", "from os import path\nLIMIT = 3\n"),
        "from": source.replace("from os import path\n", "from os import path, sep\n"),
        "rebound": source + "\n\npath = None\n",
    }[mode]
    (tmp_path / "scripts/core.py").write_text(edited.replace("value - 1", "value - 2"))
    _commit(tmp_path, "module edit")
    selection = {}
    plan.estimate(tmp_path, {"scripts/core.py": {line}}, selection, manifest)
    assert selection["scripts/core.py"] == [*expected, "tests/test_edited.py", "tests/test_fresh.py"]


@pytest.mark.parametrize(
    ("old", "new", "expected"),
    [
        ("def f(:\n", "def f():\n    pass\n", False),
        ("from os import path\n", "from os import path\nimport json\n", True),
        ("X = 1\nfrom os import path\n", "X = 1\nfrom os import path, sep\n", True),
        ("X = 1\nfrom os import path\n", "from os import path, sep\nX = 1\n", False),
        ("A = 1\nB = 2\n", "B = 2\nA = 1\n", False),
        ("A.append(1)\nA.append(2)\n", "A.append(2)\nA.append(1)\n", False),
        ("from sys import sep\n", "from os import path, sep\n", False),
        ("from os import path, sep\n", "from os import sep, path\n", True),
        ("", "from os import sep\n", True),
        ("X = 1\n", "X = 1\nimport json\n", True),
        ("X = 1\n", "X = 1\nprint(X)\n", False),
        ("", "from os import *\n", False),
        ("os = 1\n", "os = 1\nimport os.path\n", False),
        ("y = x\n", "y = x\nx = 1\n", False),
        ("def f():\n    pass\n", "def f():\n    pass\n\n\nf = 1\n", False),
        ("def f():\n    return 1\n", "import json\n\n\ndef f():\n    return 2\n", True),
        ("def f():\n    return 1\n", "@cache\ndef f():\n    return 1\n", False),
        (
            "class A:\n    def m(self):\n        return 1\n",
            "import json\n\n\nclass A:\n    def m(self):\n        return 2\n",
            True,
        ),
        ("class A:\n    pass\n", "class A(B):\n    pass\n", False),
        ("class A:\n    pass\n", "class A(metaclass=M):\n    pass\n", False),
        ("class A:\n    pass\n", "@dataclass\nclass A:\n    pass\n", False),
        ("class A:\n    X = 1\n", "class A:\n    X = 2\n", False),
        ("X = 1\n", "Y = 1\n", False),
        ("X = 1\n", "X = 1\n\n\ndef h():\n    pass\n", True),
        ("X = 1\n", "X = 1\n\n\nasync def h():\n    pass\n", True),
        ("X = 1\n", "X = 1\n\n\n@cache\ndef h():\n    pass\n", False),
        ("H = {'a': f}\n", "H = {'a': f, 'b': g}\n", True),
        ("H = {'a': f}\n", "H = {'b': g, 'a': f}\n", True),
        ("H = {'a': f}\n", "H = {'a': f, 'a': g}\n", False),
        ("H = {'a': f}\n", "H = {'a': f, 'b': g, 'b': h}\n", False),
        ("H = {'a': f}\n", "H = {'a': g, 'b': g}\n", False),
        ("H = {'a': f, 'b': g}\n", "H = {'a': f, 'c': h}\n", False),
        ("H = {'a': f}\n", "H = {'a': f, **B}\n", False),
        ("H = {'a': f}\n", "H = {'a': f, 'b': make()}\n", False),
        ("H = {'a': f}\n", "H = {'a': f, make(): g}\n", False),
        ("H = {'a': f}\n", "H = {'a': f, K: g}\n", False),
        ("H = {K: f}\n", "H = {K: f, 'b': g}\n", False),
        ("H = {1: f}\n", "H = {1: f, True: g}\n", False),
        ("H = {1: f}\n", "H = {1: f, 2: g, 2.0: h}\n", False),
        ("H = {'a': f}\n", "G = {'a': f, 'b': g}\n", False),
        ("H = {'a': f}\n", "H = ['a', 'b']\n", False),
        ("H: dict = {'a': f}\n", "H: dict = {'a': f, 'b': g}\n", False),
        ("H = ('a',)\n", "H = ('a', 'b')\n", True),
        ("H = ['a']\n", "H = ['a', 'b']\n", True),
        ("H = ['a']\n", "H = ['b', 'a']\n", False),
        ("H = ['a', 'c']\n", "H = ['a', 'b', 'c']\n", False),
        ("H = {'a'}\n", "H = {'b', 'a'}\n", True),
        ("H = ['a']\n", "H = ['a']\nH = ['a', 'b']\n", False),
        ("H = {'a': f}\nX = 1\n", "X = 1\nH = {'a': f, 'b': g}\n", False),
        ("H = {'a': f}\nG = {'b': g}\n", "G = {'b': g, 'c': h}\nH = {'a': f}\n", False),
        ("X = h\n", "X = h\n\n\ndef h():\n    pass\n", False),
    ],
)
def test_only_statements_binding_unknown_names_count_as_new(old, new, expected):
    assert plan.binds_only_new_names(old, new) is expected


@pytest.mark.parametrize(
    ("old", "new", "expected"),
    [
        ("class A:\n    X = 1\n", "class A:\n    X = 2\n    Y = 3\n", True),
        ("class A(B):\n    X = 1\n", "class A(B):\n    X = 2\n", True),
        ("class A(B):\n    pass\n", "class A(C):\n    pass\n", False),
        ("class A:\n    def m(self):\n        return 1\n", "class A:\n    def m(self):\n        return 2\n", True),
        ("class A:\n    def m(self):\n        pass\n", "class A:\n    @cache\n    def m(self):\n        pass\n", False),
        ("X = 1\n", "X = 2\n", False),
        ("def f(:\n", "def f(:\n", True),
        ("def f():\n    pass\n", "def f(:\n", False),
        ("class A:\n    X: int = 1\n", "class A:\n    X: int = 2\n", True),
        ("class A:\n    H = {'a': f}\n", "class A:\n    H = {'a': f, 'b': g}\n", False),
        ("class A:\n    H: dict = {'a': f}\n", "class A:\n    H: dict = {'a': f, 'b': g}\n", False),
    ],
)
def test_only_top_level_statement_edits_change_the_module_keys(old, new, expected):
    assert (plan._module_keys(old) == plan._module_keys(new)) is expected


@pytest.mark.parametrize(
    ("old", "new", "expected"),
    [
        ("H = {'a': f}\n", "H = {'a': f, 'b': g}\n", {"H": True}),
        ("H = {'a': f, 'b': g}\n", "H = {'a': f, 'b': g, 'c': h}\n", {"H": True}),
        ("H = ['a', 'b']\n", "H = ['a', 'b', 'c']\n", {"H": False}),
        ("H = G = {'a': f}\n", "H = G = {'a': f, 'b': g}\n", {"H": True, "G": True}),
        ("H = ['a']\nX = 1\n", "H = ['a', 'b']\nX = 1\n", {"H": False}),
        ("H = {'a': f}\n", "H = {'a': g}\n", {}),
        ("H = {'a': f}\n", "H = {'a': f}\n", {}),
    ],
)
def test_extended_tables_name_each_table_that_only_gained_entries(old, new, expected):
    assert plan.extended_tables(old, new) == expected


def test_only_unkeyed_reads_of_a_dict_table_reach_its_new_entries():
    source = (
        "def apply(name):\n    return H[name]()\n\n\n"
        "def find(name):\n    return H.get(name)\n\n\n"
        "def names():\n    return sorted(H)\n\n\n"
        "def first():\n    return L[0]\n\n\n"
        "def store():\n    H = {}\n    return O\n\n\n"
        "def guarded(name):\n    try:\n        return H[name]\n    except KeyError:\n        return None\n\n\n"
        "def cleanup(name):\n    try:\n        return H[name]\n    finally:\n        pass\n"
    )
    assert plan.table_reads(ast.parse(source), {"H": True, "L": False}) == {6, 10, 14, 24}


@pytest.mark.parametrize(
    ("old", "new", "expected"),
    [
        ("X = 1\n", "X = 1\n\n\ndef h():\n    pass\n\n\nasync def k():\n    pass\n\n\nH = [h, k]\n", {"h", "k"}),
        ("X = 1\n", "X = 1\n\n\ndef h():\n    pass\n\n\ndef k():\n    return h()\n", {"h"}),
        ("X = 1\n", "X = 1\n\n\ndef h():\n    pass\n", set()),
        ("X = 1\n", "X = 1\n\n\ndef h():\n    return h()\n", set()),
        ("def h():\n    pass\n", "def h():\n    return 1\n", set()),
        ("h = 1\n", "def h():\n    pass\n", set()),
        ("X = 1\n", "@cache\ndef h():\n    pass\n", set()),
        ("X = 1\n", "class A:\n    def h(self):\n        pass\n", set()),
        (None, "def h():\n    pass\n", set()),
        ("def f(:\n", "def h():\n    pass\n", set()),
        ("def f(:\n", "def h():\n    pass\n\n\nH = [h]\n", set()),
    ],
)
def test_new_functions_are_undecorated_top_level_functions_the_old_source_never_named(old, new, expected):
    assert plan.new_functions(old, ast.parse(new)) == expected


TABLE_SOURCE = (
    "def f(value):\n    return value + 1\n\n\n"
    "def g(value):\n    return value - 1\n\n\n"
    'HANDLERS = {"f": f}\n\n\n'
    "def apply(name, value):\n    return HANDLERS[name](value)\n\n\n"
    "def names():\n    return sorted(HANDLERS)\n"
)


@pytest.mark.parametrize(
    ("mode", "mention", "expected"),
    [
        ("handler", False, ["tests/test_core.py::TestSpawn::test_child"]),
        ("nested", False, ["tests/test_core.py::TestSpawn::test_child"]),
        ("entry", False, ["tests/test_core.py::TestSpawn::test_child", "tests/test_core.py::test_g"]),
        (
            "handler",
            True,
            [
                "tests/test_core.py::TestSpawn::test_child",
                "tests/test_core.py::test_f",
                "tests/test_core.py::test_g",
                "tests/test_core.py::test_other",
            ],
        ),
    ],
)
def test_a_new_handler_table_entry_selects_only_the_tests_that_reach_it(tmp_path, monkeypatch, mode, mention, expected):
    from coverage import CoverageData

    from scripts.dep_manifest import build

    _recorded_project(tmp_path, monkeypatch)
    (tmp_path / "scripts/core.py").write_text(TABLE_SOURCE)
    if mention:
        test_core = tmp_path / "tests/test_core.py"
        test_core.write_text("from scripts.core import HANDLERS\n" + test_core.read_text())
    commit = _commit(tmp_path, "handler table")
    data = CoverageData(basename=str(tmp_path / ".coverage"))
    for test, lines in (
        ("tests/test_core.py::test_f", [2, 13]),
        ("tests/test_core.py::test_g", [6]),
        ("tests/test_core.py::test_other", [13]),
        ("tests/test_core.py::TestSpawn::test_child", [17]),
    ):
        data.set_context(f"{test}|run")
        data.add_lines({str(tmp_path / "scripts/core.py"): lines})
    data.write()
    manifest = build(tmp_path / ".coverage", [], tmp_path, commit, "test")
    if mode == "handler":
        edited = TABLE_SOURCE.replace(
            'HANDLERS = {"f": f}', 'def h(value):\n    return value * 2\n\n\nHANDLERS = {"f": f, "h": h}'
        )
        changed = "    return value * 2"
    elif mode == "nested":
        edited = TABLE_SOURCE.replace(
            'HANDLERS = {"f": f}',
            "def h(value):\n    def inner():\n        return value * 2\n\n    return inner()\n\n\n"
            'HANDLERS = {"f": f, "h": h}',
        )
        changed = "        return value * 2"
    else:
        edited = TABLE_SOURCE.replace('{"f": f}', '{"f": f, "g": g}').replace("value - 1", "value - 2")
        changed = "    return value - 2"
    (tmp_path / "scripts/core.py").write_text(edited)
    _commit(tmp_path, "table edit")
    selection = {}
    plan.estimate(tmp_path, {"scripts/core.py": {edited.splitlines().index(changed) + 1}}, selection, manifest)
    assert selection["scripts/core.py"] == [*expected, "tests/test_edited.py", "tests/test_fresh.py"]


def test_plan_publishes_covering_test_ids_and_checks_their_files(tmp_path, monkeypatch):
    manifest = _recorded_project(tmp_path, monkeypatch)
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "output"))
    monkeypatch.setattr("sys.argv", ["plan", "--repository", "owner/repo"])
    monkeypatch.setattr(plan, "own_bases", lambda *args: ["base"])
    monkeypatch.setattr(plan, "touches_code", lambda *args: True)
    monkeypatch.setattr(plan, "discover_changes", lambda *args: {"scripts/core.py": {6}})
    monkeypatch.setattr(plan, "find_record", lambda *args: ({"id": 7}, manifest))
    assert plan.main() == 0
    assert json.loads((tmp_path / ".mutation-selection.json").read_text()) == {"scripts/core.py": NARROWED}
    assert "browser=false" in (tmp_path / "output").read_text().splitlines()


def test_tests_whose_recorded_code_changed_since_the_record_stay_selected(tmp_path, monkeypatch):
    manifest = _recorded_project(tmp_path, monkeypatch)
    manifest["tests"]["tests/test_core.py::test_other"]["files"] = ["scripts/rules.json"]
    core = tmp_path / "scripts/core.py"
    core.write_text(core.read_text().replace("value + 1", "g(value)"))
    (tmp_path / "scripts/rules.json").write_text("{}\n")
    _commit(tmp_path, "drift")
    selection = {}
    plan.estimate(tmp_path, {"scripts/core.py": {6}}, selection, manifest)
    assert selection == {
        "scripts/core.py": [
            "tests/test_core.py::test_f",
            "tests/test_core.py::test_g",
            "tests/test_core.py::test_other",
            "tests/test_edited.py",
            "tests/test_fresh.py",
        ]
    }


@pytest.mark.parametrize(
    "cause",
    ["helper", "dependency", "root module", "workflow", "new function", "unrecorded test", "edited test", "no commit"],
)
def test_selection_keeps_whole_files_where_recorded_coverage_cannot_speak(tmp_path, monkeypatch, cause):
    manifest = _recorded_project(tmp_path, monkeypatch)
    edits = {
        "helper": ("tests/conftest.py", "X = 1\n"),
        "dependency": (".github/test-requirements.lock", "pytest==8.4.2\n"),
        "root module": ("setup.py", "X = 1\n"),
        "workflow": (".github/workflows/test.yml", "env:\n  FLAG: 1\n"),
        "edited test": ("tests/test_core.py", "\n# edited\n"),
        "new function": ("scripts/core.py", "\n\ndef h(value):\n    return value * 2\n"),
        "unrecorded test": ("tests/test_core.py", "\n\ndef test_skipped_when_recorded():\n    pass\n"),
    }
    if cause in edits:
        path, text = edits[cause]
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        appended = cause in ("new function", "unrecorded test", "edited test")
        target.write_text((target.read_text() if appended else "") + text)
        head = _commit(tmp_path, cause)
        if cause == "unrecorded test":
            manifest["commit"] = head
    if cause == "no commit":
        del manifest["commit"]
    selection = {}
    plan.estimate(tmp_path, {"scripts/core.py": {10} if cause == "new function" else {6}}, selection, manifest)
    assert selection == {"scripts/core.py": WHOLE}


@pytest.mark.feature("tracked-test-lock-cache-keys")
def test_record_drift_treats_a_test_requirements_lock_change_as_global(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest = _recorded_project(tmp_path, monkeypatch)
    assert plan.record_drift(tmp_path, manifest) is not None
    lock = tmp_path / ".github/test-requirements.lock"
    lock.parent.mkdir()
    lock.write_text("pytest==8.4.2\n")
    _commit(tmp_path, "lock")
    assert plan.record_drift(tmp_path, manifest) is None


@pytest.mark.feature("test-install-inputs-cache-keys")
@pytest.mark.parametrize("path", [".github/test-excludes.txt", ".github/test-constraints.txt"])
def test_record_drift_treats_a_test_excludes_or_constraints_change_as_global(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    manifest = _recorded_project(tmp_path, monkeypatch)
    assert plan.record_drift(tmp_path, manifest) is not None
    (tmp_path / path).parent.mkdir()
    (tmp_path / path).write_text("new\n")
    _commit(tmp_path, "install input")
    assert plan.record_drift(tmp_path, manifest) is None


def test_a_changed_tests_data_file_adds_only_the_tests_that_read_it(tmp_path, monkeypatch):
    manifest = _recorded_project(tmp_path, monkeypatch)
    manifest["tests"]["tests/test_core.py::test_other"]["files"] = ["tests/data/rules.json"]
    (tmp_path / "tests/data").mkdir()
    (tmp_path / "tests/data/rules.json").write_text("{}\n")
    _commit(tmp_path, "data")
    selection = {}
    plan.estimate(tmp_path, {"scripts/core.py": {6}}, selection, manifest)
    assert selection == {"scripts/core.py": sorted([*NARROWED, "tests/test_core.py::test_other"])}


WORKFLOW = (
    "env:\n  FLAG: {env}\njobs:\n  split:\n    runs-on: {split}\n  unit:\n    needs: split\n"
    "    timeout-minutes: {timeout}\n    steps:\n      - run: {unit}\n  unit-selected:\n    steps:\n"
    "      - run: {selected}\n  lint:\n    steps:\n      - run: {lint}\n"
)
RECORDED_WORKFLOW = {"env": "1", "split": "x", "unit": "pytest", "timeout": 10, "selected": "pytest", "lint": "ruff"}


@pytest.mark.parametrize(
    "edit,expected",
    [
        ({"lint": "ruff check"}, sorted([*NARROWED, "tests/test_core.py::test_other"])),
        ({"split": "y"}, WHOLE),
        ({"timeout": 20}, sorted([*NARROWED, "tests/test_core.py::test_other"])),
        ({"unit": "pytest -x"}, WHOLE),
        ({"selected": "pytest -x"}, WHOLE),
        ({"env": "2"}, WHOLE),
    ],
)
def test_a_workflow_edit_drops_narrowing_only_when_it_changes_the_test_command(tmp_path, monkeypatch, edit, expected):
    manifest = {**_recorded_project(tmp_path, monkeypatch), "version": 2}
    manifest["tests"]["tests/test_core.py::test_other"]["files"] = [".github/workflows/test.yml"]
    workflow = tmp_path / ".github/workflows/test.yml"
    workflow.parent.mkdir(parents=True)
    workflow.write_text(WORKFLOW.format(**RECORDED_WORKFLOW))
    manifest["commit"] = _commit(tmp_path, "recorded workflow")
    workflow.write_text(WORKFLOW.format(**{**RECORDED_WORKFLOW, **edit}))
    _commit(tmp_path, "workflow")
    selection = {}
    plan.estimate(tmp_path, {"scripts/core.py": {6}}, selection, manifest)
    assert selection == {"scripts/core.py": expected}


def test_a_path_whose_covering_tests_are_gone_keeps_its_selected_files(tmp_path, monkeypatch):
    manifest = _recorded_project(tmp_path, monkeypatch)
    manifest["commit"] = subprocess.check_output([*GIT, "-C", str(tmp_path), "rev-parse", "HEAD"], text=True).strip()
    manifest["tests"] = {
        **{f"tests/test_core.py::{name}": {"units": [0], "escapes": False} for name in ("test_f", "test_g")},
        "tests/test_core.py::test_other": {"units": [2], "escapes": False},
        "tests/test_core.py::TestSpawn::test_child": {"units": [0], "escapes": False},
        "tests/test_edited.py::test_new": {"units": [0], "escapes": False},
        "tests/test_fresh.py::test_fresh": {"units": [2], "escapes": False},
        "tests/test_gone.py::test_g": {"units": [1], "escapes": False},
    }
    selection = {}
    plan.estimate(tmp_path, {"scripts/core.py": {6}}, selection, manifest)
    assert selection == {"scripts/core.py": WHOLE}


UNIT_JOBS = {"unit": {"needs": "split", "steps": [{"run": "pytest"}]}, "unit-selected": {"steps": [{"run": "pytest"}]}}


@pytest.mark.parametrize(
    "edit,expected",
    [
        ({"jobs": {**UNIT_JOBS, "split": {"runs-on": "y"}}}, True),
        ({"jobs": {**UNIT_JOBS, "unit-selected": {"needs": ["select"], "steps": [{"run": "pytest"}]}}}, False),
        ({"jobs": {**UNIT_JOBS, "lint": {"runs-on": "y"}}}, False),
        ({"jobs": {**UNIT_JOBS, "unit": {**UNIT_JOBS["unit"], "needs": ["split", "count"]}}}, False),
        ({"jobs": {**UNIT_JOBS, "unit": {**UNIT_JOBS["unit"], "if": "always()"}}}, False),
        ({"jobs": {**UNIT_JOBS, "unit": {**UNIT_JOBS["unit"], "outputs": {"a": "b"}}}}, False),
        ({"jobs": {**UNIT_JOBS, "unit": {**UNIT_JOBS["unit"], "runs-on": "other"}}}, True),
        ({"jobs": {**UNIT_JOBS, "unit-selected": {"steps": []}}}, True),
        ({"jobs": {"unit": UNIT_JOBS["unit"]}}, True),
        ({"jobs": {**UNIT_JOBS, "unit": "pytest"}}, True),
        ({"jobs": {"unit-selected": UNIT_JOBS["unit-selected"]}}, True),
        ({"jobs": UNIT_JOBS, "defaults": {"run": {"shell": "sh"}}}, True),
        ({"jobs": UNIT_JOBS, "env": {"FLAG": "1"}}, True),
        ({"jobs": []}, True),
    ],
)
def test_only_the_jobs_running_recorded_tests_decide_a_collection_change(edit, expected):
    import yaml

    old = yaml.safe_dump({"jobs": UNIT_JOBS})
    jobs = plan.COLLECTING_JOBS[plan.TEST_WORKFLOW]
    assert plan.collection_changed(old, yaml.safe_dump(edit), jobs) is expected
    assert plan.collection_changed(old, old, jobs) is False
    assert plan.collection_changed(old, "jobs: [", jobs) is True
    unit_only = yaml.safe_dump({"jobs": {"unit": UNIT_JOBS["unit"]}})
    assert (
        plan.collection_changed(unit_only, yaml.safe_dump({"jobs": {"unit": UNIT_JOBS["unit"], "lint": {}}}), jobs)
        is False
    )


@pytest.mark.feature("one-mutation-run")
@pytest.mark.parametrize(
    "edit,expected",
    [
        ({"steps": [{"run": "collect"}]}, True),
        ({"runs-on": "other"}, True),
        ({"if": "always()"}, False),
        ({"timeout-minutes": 30}, False),
    ],
)
def test_the_statistics_job_of_the_mutation_run_decides_a_collection_change(
    edit: dict[str, object], expected: bool
) -> None:
    import yaml

    proofs = ".github/workflows/proofs.yml"
    assert set(plan.COLLECTING_JOBS) == {plan.TEST_WORKFLOW, proofs}
    job, jobs = "gate-mutation-stats", plan.COLLECTING_JOBS[proofs]
    assert jobs == (job,)
    assert job in yaml.safe_load((Path(__file__).resolve().parents[1] / proofs).read_text())["jobs"]
    held: dict[str, dict[str, object]] = {job: {"steps": [{"run": "pytest"}]}, "tests": {"runs-on": "x"}}
    old = yaml.safe_dump({"jobs": held})
    edited, beside = {**held, job: {**held[job], **edit}}, {**held, "tests": {"runs-on": "y"}}
    assert plan.collection_changed(old, yaml.safe_dump({"jobs": edited}), jobs) is expected
    assert plan.collection_changed(old, yaml.safe_dump({"jobs": beside}), jobs) is False


@pytest.mark.parametrize(
    "importer,extra,changed,narrowed",
    [
        ("from tests.helpers import H\n", {}, "tests/helpers.py", False),
        ("from tests import helpers\n", {}, "tests/helpers.py", False),
        ("from .helpers import H\n", {}, "tests/helpers.py", False),
        ("import helpers\n", {}, "tests/helpers.py", False),
        ('HELPER = "tests/helpers.py"\n', {}, "tests/helpers.py", False),
        ("from tests.chain import H\n", {"tests/chain.py": "from tests.helpers import H\n"}, "tests/helpers.py", False),
        ("", {"scripts/uses.py": "from tests.helpers import H\n"}, "tests/helpers.py", False),
        ("", {"tests/__init__.py": "X = 1\n"}, "tests/__init__.py", False),
        ("", {"tests/nested/conftest.py": "X = 1\n"}, "tests/nested/conftest.py", True),
        (
            "from tests.chain import H\n",
            {"tests/chain.py": "from tests.helpers import H\n", "tests/helpers.py": "from tests.chain import H\n"},
            "tests/helpers.py",
            False,
        ),
        ("import tests.pkg\n", {"tests/pkg/__init__.py": "X = 1\n"}, "tests/pkg/__init__.py", False),
        (
            "",
            {"tests/test_unrelated.py": "X = 1\n", "scripts/uses.py": "from tests.test_unrelated import X\n"},
            "tests/test_unrelated.py",
            False,
        ),
        ("", {"tests/test_unrelated.py": "X = 1\n"}, "tests/test_unrelated.py", True),
        ("from tests.test_shared import X\n", {"tests/test_shared.py": "X = 1\n"}, "tests/test_shared.py", False),
        ("", {}, "tests/helpers.py", True),
        ("from tests.helpers_extra import H\n", {"tests/helpers_extra.py": "H = 1\n"}, "tests/helpers.py", True),
        ("from tests.chain import H\n", {"tests/chain.py": "H = 1\n"}, "tests/helpers.py", True),
    ],
)
def test_a_shared_helper_edit_keeps_whole_only_the_test_files_it_reaches(
    tmp_path, monkeypatch, importer, extra, changed, narrowed
):
    manifest = _recorded_project(tmp_path, monkeypatch)
    core = tmp_path / "tests/test_core.py"
    core.write_text(importer + core.read_text())
    (tmp_path / "tests/helpers.py").write_text("H = 1\n")
    for path, text in extra.items():
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text(text)
    manifest["commit"] = _commit(tmp_path, "recorded helpers")
    (tmp_path / changed).write_text((tmp_path / changed).read_text() + "H = 2\n")
    _commit(tmp_path, "helper")
    selection = {}
    plan.estimate(tmp_path, {"scripts/core.py": {6}}, selection, manifest)
    assert selection == {"scripts/core.py": NARROWED if narrowed else WHOLE}


def test_an_unparsable_file_still_reaches_the_modules_its_text_names():
    assert plan._reach_keys("tests/a.py", "from tests.helpers import (\n") == {"tests", "tests.helpers"}
    assert plan._reach_keys("tests/pkg/__init__.py", "from . import b\n") == {"tests", "tests.pkg", "tests.pkg.b"}
    assert plan._reach_keys("tests/a.py", 'run("tests/x/y.py")\n') == {"tests/x/y.py", "y.py"}
    assert plan._reach_keys("tests/a.py", "# see tests/x/y.py.\n# not y.pyc\n") == {"tests/x/y.py", "y.py"}
    assert plan._reach_keys("tests/a.py", "tests/x/y.pyX\n") == set()
    assert plan._reach_keys("tests/a/b.py", "from tests import c\n") == {"tests", "tests.c"}
    assert plan._reach_keys("tests/a/b.py", "from ..d import e\n") == {"tests", "tests.d", "tests.d.e"}


@pytest.mark.parametrize(
    "path,version,narrowed",
    [
        (".github/workflows/lint.yml", 2, True),
        (".github/workflows/lint.yml", 1, False),
        (".github/workflows/test.yml", 2, False),
        (".github/workflows/helper.py", 2, False),
    ],
)
def test_an_edit_to_a_workflow_that_runs_no_recorded_test_keeps_narrowing(
    tmp_path, monkeypatch, path, version, narrowed
):
    manifest = {**_recorded_project(tmp_path, monkeypatch), "version": version}
    (tmp_path / path).parent.mkdir(parents=True)
    (tmp_path / path).write_text("a: 1\n")
    _commit(tmp_path, "workflow")
    selection = {}
    plan.estimate(tmp_path, {"scripts/core.py": {6}}, selection, manifest)
    assert selection == {"scripts/core.py": NARROWED if narrowed else WHOLE}
