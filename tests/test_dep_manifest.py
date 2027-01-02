import ast
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import sysconfig
from collections.abc import Iterator
from pathlib import Path
from types import FrameType, SimpleNamespace
from typing import Any

import pytest
import yaml
from coverage import CoverageData

from scripts import dep_manifest
from scripts.ci_test_plan import UNIT_JOBS
from tests.dep_inputs import ESCAPES, DepInputs

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "test.yml"

SOURCE = """import os

LIMIT = 3


def double(value):
    return value * 2


class Box:
    size = LIMIT

    def grow(self, value):
        def inner():
            return value + 1

        return inner()


def unused():
    return os.sep
"""


def _job(name):
    return yaml.safe_load(WORKFLOW.read_text())["jobs"][name]


def _step(job, name):
    return next(step for step in _job(job)["steps"] if step.get("name") == name)


def _deselect_in_test_count(
    tmp_path: Path, head_manifest: str, package: str = "scripts"
) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    collected = ["tests/test_a.py::one", "tests/test_a.py::two", "tests/test_b.py::one", "tests/test_b.py::new"]
    reused = ["tests/test_a.py::one", "tests/test_a.py::two", "tests/test_b.py::one"]
    runner = tmp_path / "runner"
    workspace = tmp_path / "workspace"
    for checkout, manifest in (
        (runner / "planner", (ROOT / "scripts" / "dep_manifest.py").read_text()),
        (workspace, head_manifest),
    ):
        (checkout / package).mkdir(parents=True)
        (checkout / package / "__init__.py").write_text("")
        (checkout / package / "dep_manifest.py").write_text(manifest)
    (workspace / "reused-tests.json").write_text(json.dumps({"tests": reused}))
    (runner / "collected.json").write_text(json.dumps(collected))
    env = {
        **os.environ,
        "RUNNER_TEMP": str(runner),
        "GITHUB_WORKSPACE": str(workspace),
        "PYTHON_PATH": sys.executable,
        "DEV_PLAN": str(workspace / "reused-tests.json"),
    }
    run = _step("collect", "Deselect the reused tests")["run"]
    subprocess.run(["bash", "-eo", "pipefail", "-c", run], cwd=workspace, env=env, check=True)
    return json.loads((runner / "reused.json").read_text()), dep_manifest.deselect(reused, collected)


def test_lines_map_to_the_innermost_function_and_definitions_to_their_scope() -> None:
    units = dep_manifest.line_units(SOURCE)
    assert units[7] == "double"
    assert units[15] == "Box.grow.inner"
    assert units[14] == units[17] == "Box.grow"
    assert units[11] == units[13] == "Box"
    assert 6 not in units


def test_a_body_change_moves_its_function_and_a_new_definition_moves_its_scope() -> None:
    assert dep_manifest.changed_units(SOURCE, SOURCE.replace("value * 2", "value * 3")) == {"double"}
    assert dep_manifest.changed_units(SOURCE, SOURCE + "\n\ndef added():\n    return 1\n") == {"added", "<module>"}
    assert dep_manifest.changed_units(SOURCE, SOURCE.replace("LIMIT = 3", "LIMIT = 4")) == {"<module>"}
    assert dep_manifest.changed_units(SOURCE, SOURCE.replace("value + 1", "value + 2")) == {
        "Box.grow",
        "Box.grow.inner",
    }
    assert dep_manifest.changed_units(SOURCE, "def broken(:\n") >= {"<module>", "double", "Box.grow", "unused"}
    assert dep_manifest.changed_units(SOURCE, None) == set(dep_manifest.unit_hashes(SOURCE))
    assert dep_manifest.changed_units(SOURCE, SOURCE.replace("LIMIT = 3", "# limit\nLIMIT = 3")) == set()
    feed = "A = 1\n\fB = 2\n\n\ndef f():\n    return 1\n"
    assert dep_manifest.changed_units(feed, feed.replace("return 1", "return 2")) == {"f"}
    texts = 'NOTE = """\n# one\n"""\n'
    assert dep_manifest.changed_units(texts, texts.replace("# one", "# two")) == {"<module>"}


def test_a_build_without_input_reports_is_red(tmp_path, capsys):
    (tmp_path / "inputs").mkdir()
    argv = ["build", "--coverage", str(tmp_path / ".coverage"), "--inputs", str(tmp_path / "inputs")]
    assert dep_manifest.main([*argv, "--commit", "abc", "--environment", "x", "--out", str(tmp_path / "m.json")]) == 1
    assert "No dependency input reports" in capsys.readouterr().err


def _measure(tmp_path):
    package = tmp_path / "hooks"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "sample.py").write_text(SOURCE)
    path = str(package / "sample.py")
    data = CoverageData(basename=str(tmp_path / ".coverage"))
    measured = {
        "": [(-1, 1), (1, 3), (3, 6), (6, 10), (10, 11), (11, 13), (13, 20), (20, -1)],
        "tests/test_a.py::test_double|run": [(-6, 7), (7, -6)],
        "tests/test_b.py::test_grow[1]|run": [(-13, 14), (14, 17), (17, -13), (-14, 15), (15, -14)],
    }
    for context, arcs in measured.items():
        data.set_context(context)
        data.add_arcs({path: arcs})
    data.write()
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    reports = [
        {"test": "tests/test_a.py::test_double", "files": [], "escapes": False, "loaded": ["tests/test_a.py"]},
        {"test": "tests/test_b.py::test_grow[1]", "files": [], "escapes": False, "loaded": ["tests/test_b.py"]},
        {
            "test": "tests/test_c.py::test_nothing",
            "files": ["docs/data.json"],
            "escapes": True,
            "loaded": ["tests/test_c.py"],
        },
    ]
    (inputs / "w.jsonl").write_text("".join(json.dumps(report) + "\n" for report in reports))
    return dep_manifest.build(tmp_path / ".coverage", sorted(inputs.glob("*.jsonl")), tmp_path, "abc", "py3.12-x")


def _units(manifest, test):
    return {manifest["units"][number] for number in manifest["tests"][test]["units"]}


def test_the_manifest_holds_the_functions_each_test_executed(tmp_path: Path) -> None:
    manifest = _measure(tmp_path)
    assert manifest["commit"] == "abc" and manifest["environment"] == "py3.12-x"
    assert _units(manifest, "tests/test_a.py::test_double") == {"hooks/sample.py::double"}
    assert _units(manifest, "tests/test_b.py::test_grow[1]") == {
        "hooks/sample.py::Box.grow",
        "hooks/sample.py::Box.grow.inner",
    }
    assert manifest["tests"]["tests/test_c.py::test_nothing"] == {
        "units": [],
        "files": ["docs/data.json"],
        "escapes": True,
    }


def test_the_manifest_preserves_each_contexts_executed_lines(tmp_path):
    manifest = _measure(tmp_path)
    assert manifest["lines"]["tests/test_a.py::test_double"] == {"hooks/sample.py": [7]}
    assert manifest["lines"]["tests/test_b.py::test_grow[1]"] == {"hooks/sample.py": [14, 15, 17]}
    assert "tests/test_c.py::test_nothing" not in manifest["lines"]


@pytest.mark.feature("manifest-coverage-source-parsing")
def test_unexecuted_sources_are_not_read_while_building_the_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "ran.py"
    source.write_text("def f():\n    return 1\n")
    unused = tmp_path / "unused.py"
    unused.write_text("def unused():\n    return 2\n")
    data = CoverageData(basename=str(tmp_path / ".coverage"))
    data.set_context("tests/test_a.py::test_f|run")
    data.add_arcs({str(source): [(-1, 2), (2, -1)]})
    data.touch_file(str(unused))
    data.write()
    read_text = Path.read_text

    def read_used(path: Path, *args: Any, **kwargs: Any) -> str:
        assert path != unused, "a source without executed lines needs no parsing"
        return read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_used)
    assert dep_manifest._executed(tmp_path / ".coverage", tmp_path) == (
        {"tests/test_a.py::test_f": {"ran.py::f"}},
        {"tests/test_a.py::test_f": {"ran.py": [2]}},
        set(),
    )


@pytest.mark.feature("manifest-coverage-source-parsing")
def test_units_inside_exception_groups_and_match_cases_keep_their_nested_scope() -> None:
    source = (
        "try:\n"
        "    pass\n"
        "except* ValueError:\n"
        "    async def recover():\n"
        "        match 1:\n"
        "            case 1:\n"
        "                class Box:\n"
        "                    def value(self):\n"
        "                        return 1\n"
        "        return Box\n"
    )
    assert dep_manifest.line_units(source) == {
        5: "recover",
        6: "recover",
        7: "recover",
        8: "recover.Box",
        9: "recover.Box.value",
        10: "recover",
    }


def test_a_planted_change_to_one_function_invalidates_exactly_the_tests_that_ran_it(tmp_path):
    manifest = _measure(tmp_path)
    planted = [("hooks/sample.py", SOURCE, SOURCE.replace("value * 2", "value * 3"))]
    hit, cause = dep_manifest.invalidated(manifest, planted)
    assert cause is None
    assert hit == {"tests/test_a.py::test_double", "tests/test_c.py::test_nothing"}
    unrun = [("hooks/sample.py", SOURCE, SOURCE.replace("os.sep", "os.pathsep"))]
    assert dep_manifest.invalidated(manifest, unrun)[0] == {"tests/test_c.py::test_nothing"}


def test_tests_files_and_global_inputs_invalidate_their_dependants(tmp_path):
    manifest = _measure(tmp_path)
    assert dep_manifest.invalidated(manifest, [("tests/test_b.py", "", "x")])[0] == {
        "tests/test_b.py::test_grow[1]",
        "tests/test_c.py::test_nothing",
    }
    assert dep_manifest.invalidated(manifest, [("tests/conftest.py", "", "x")])[0] == set(manifest["tests"])
    assert dep_manifest.invalidated(manifest, [("tests/helpers/x.py", "", "x")])[0] == {"tests/test_c.py::test_nothing"}
    escaped = dep_manifest.invalidated(manifest, [("tests/data/x.json", None, None)])[0]
    assert escaped == {"tests/test_c.py::test_nothing"}
    assert dep_manifest.invalidated(manifest, [("docs/data.json", None, None)])[0] == {"tests/test_c.py::test_nothing"}
    assert dep_manifest.invalidated(manifest, [("docs/other.md", None, None)])[0] == set()
    hit, cause = dep_manifest.invalidated(manifest, [(".github/workflows/test.yml", None, None)])
    assert hit == set(manifest["tests"]) and cause == ".github/workflows/test.yml"
    assert dep_manifest.invalidated(manifest, [("profiles/x.py", "", "y")])[1] == "profiles/x.py"


def _record_of_loads() -> dict[str, Any]:
    """A record where a and b loaded the kit helper, c loaded another one and d left no whole record."""
    modules = {
        "tests/test_a.py": ["tests/__init__.py", "tests/kit.py", "tests/test_a.py"],
        "tests/test_b.py": ["tests/__init__.py", "tests/kit.py", "tests/test_a.py", "tests/test_b.py"],
        "tests/test_c.py": ["tests/__init__.py", "tests/deep/near.py", "tests/test_c.py"],
        "tests/test_d.py": None,
    }
    tests = {f"{module}::test_it": {"units": [], "files": [], "escapes": False} for module in modules}
    return {"version": 2, "commit": "c", "environment": "e", "units": [], "loaded": modules, "tests": tests}


def _hit_modules(manifest: dict[str, Any], path: str, old: str | None = "", new: str | None = "x") -> str:
    hit, cause = dep_manifest.invalidated(manifest, [(path, old, new)])
    assert cause is None
    return "".join(sorted(test.removeprefix("tests/test_")[0] for test in hit))


@pytest.mark.feature("changed-helper-reruns-its-loaders")
def test_a_changed_helper_reruns_the_tests_that_loaded_it_and_those_without_a_record() -> None:
    manifest = _record_of_loads()
    assert _hit_modules(manifest, "tests/kit.py") == "abd"
    assert _hit_modules(manifest, "tests/kit.py", new=None) == "abd"
    assert _hit_modules(manifest, "tests/deep/near.py") == "cd"
    assert _hit_modules(manifest, "tests/unused.py") == "d"
    del manifest["loaded"]["tests/test_c.py"]
    assert _hit_modules(manifest, "tests/kit.py") == "abcd"
    del manifest["loaded"]
    assert _hit_modules(manifest, "tests/unused.py") == "abcd"


@pytest.mark.feature("changed-helper-reruns-its-loaders")
@pytest.mark.parametrize(
    "path",
    ["tests/conftest.py", "tests/deep/conftest.py", "tests/dep_inputs.py", "tests/dep_child.py", "tests/dep_git.py"],
)
def test_a_changed_conftest_or_recorder_file_reruns_every_test(path: str) -> None:
    assert _hit_modules(_record_of_loads(), path) == "abcd"


@pytest.mark.feature("changed-helper-reruns-its-loaders")
def test_a_new_helper_reruns_the_tests_whose_import_it_can_shadow() -> None:
    manifest = _record_of_loads()
    assert _hit_modules(manifest, "tests/deep/fresh.py", old=None) == "d"
    assert _hit_modules(manifest, "tests/loose/near.py", old=None) == "cd"
    assert _hit_modules(manifest, "tests/deep/__init__.py", old=None) == "abcd"
    assert _hit_modules(manifest, "tests/loose/json.py", old=None) == "abcd"


@pytest.mark.feature("changed-helper-reruns-its-loaders")
def test_a_changed_test_module_reruns_the_modules_that_loaded_it() -> None:
    assert _hit_modules(_record_of_loads(), "tests/test_a.py") == "abd"


@pytest.mark.feature("changed-helper-reruns-its-loaders")
def test_a_test_without_a_whole_record_reruns_whatever_changed() -> None:
    assert _hit_modules(_record_of_loads(), "docs/other.md") == "d"


@pytest.mark.feature("changed-helper-reruns-its-loaders")
def test_the_manifest_holds_what_each_test_module_loaded_and_null_for_one_without_a_whole_report(
    tmp_path: Path,
) -> None:
    rows = [
        {"test": "tests/test_a.py::one", "files": [], "escapes": False, "loaded": ["tests/kit.py"]},
        {"test": "tests/test_a.py::two", "files": [], "escapes": False, "loaded": ["tests/late.py"]},
        {"test": "tests/test_b.py::one", "files": [], "escapes": False, "loaded": ["tests/test_b.py"]},
        {"test": "tests/test_b.py::two", "files": [], "escapes": False},
    ]
    report = tmp_path / "part.jsonl"
    report.write_text("".join(json.dumps(row) + "\n" for row in rows))
    manifest = dep_manifest.build(tmp_path / ".coverage", [report], tmp_path, "c", "e")
    assert manifest["loaded"] == {"tests/test_a.py": ["tests/kit.py", "tests/late.py"], "tests/test_b.py": None}
    whole = {**manifest, "loaded": {"tests/test_a.py": ["tests/more.py"], "tests/test_b.py": ["tests/test_b.py"]}}
    merged = dep_manifest.merge([manifest, whole], "c", "e")
    assert merged["loaded"] == {
        "tests/test_a.py": ["tests/kit.py", "tests/late.py", "tests/more.py"],
        "tests/test_b.py": None,
    }
    assert dep_manifest.unpack(json.loads(json.dumps(dep_manifest.pack(merged))))["loaded"] == merged["loaded"]


@pytest.mark.feature("changed-helper-reruns-its-loaders")
def test_a_part_without_the_map_leaves_its_test_modules_without_a_record() -> None:
    old = _record_of_loads()
    del old["loaded"]
    merged = dep_manifest.merge([{**part, "loading": [], "lines": {}} for part in (_record_of_loads(), old)], "c", "e")
    assert merged["loaded"] == dict.fromkeys(_record_of_loads()["loaded"])


@pytest.mark.feature("missing-helper-reruns-its-askers")
def test_a_helper_that_appears_reruns_the_modules_that_asked_for_it_alone() -> None:
    manifest = _record_of_loads()
    del manifest["loaded"]["tests/test_d.py"], manifest["tests"]["tests/test_d.py::test_it"]
    paths = ["tests/gone.py", "scripts/gone.py", "tests/test_gone.py"]
    assert [_hit_modules(manifest, path, old=None) for path in paths] == ["", "", ""]
    manifest["absent"] = {"tests/test_a.py": paths[:1], "tests/test_c.py": paths[1:]}
    assert [_hit_modules(manifest, path, old=None) for path in paths] == ["a", "c", "c"]
    assert _hit_modules(manifest, "tests/deep/gone.py", old=None) == ""
    planned = dep_manifest.plan(manifest, [("tests/gone.py", None, "x")], "41")
    assert planned["tests"] == ["tests/test_b.py::test_it", "tests/test_c.py::test_it"]


@pytest.mark.feature("missing-document-reruns-its-askers")
def test_a_document_that_appears_reruns_the_tests_that_looked_for_it_alone() -> None:
    def test(*kinds: str) -> dict[str, Any]:
        reasons = {"reasons": [[kind, "hooks/a.py", False] for kind in kinds]} if kinds else {}
        return {"units": [], "files": [], "escapes": bool(kinds), **reasons}

    tests = {
        "file": test("importlib", "read.failed:profiles/a/note.json"),
        "child": test("subprocess.Popen:read.failed:profiles/a/note.json"),
        "folder": test("read.failed:profiles/a"),
        "near": test("read.failed:profiles/a/note.json.old", "read.failed:note.json"),
        "shell": test("subprocess.Popen:sh"),
        "legacy": {"units": [], "files": [], "escapes": True},
        "plain": test(),
    }
    manifest = {"version": 2, "commit": "c", "units": [], "tests": tests}

    def hit(path: str) -> set[str]:
        return dep_manifest.invalidated(manifest, [(path, None, None)])[0]

    assert hit("profiles/a/note.json") == {"file", "child", "folder"}
    assert hit("profiles/a/deep/other.md") == {"folder"}
    assert hit("profiles/b.md") == hit("profiles") == set()
    assert hit("scripts/tool.sh") == tests.keys() - {"plain"}


@pytest.mark.feature("missing-helper-reruns-its-askers")
def test_the_manifest_holds_the_missing_helpers_each_test_module_asked_for(tmp_path: Path) -> None:
    def built(*asked: list[str] | None) -> dict[str, Any]:
        rows = [
            {"test": f"tests/test_a.py::test_{number}", "files": [], "escapes": False, "loaded": []}
            | ({} if absent is None else {"absent": absent})
            for number, absent in enumerate(asked)
        ]
        report = tmp_path / "part.jsonl"
        report.write_text("".join(json.dumps(row) + "\n" for row in rows))
        return dep_manifest.build(tmp_path / ".coverage", [report], tmp_path, "c", "e")

    first, second, none = built(["tests/one.py"], ["tests/late.py"], None), built(["tests/two.py"]), built(None)
    assert first["absent"] == {"tests/test_a.py": ["tests/late.py", "tests/one.py"]}
    assert "absent" not in none and "absent" not in dep_manifest.merge([none], "c", "e")
    merged = dep_manifest.merge([first, second, none], "c", "e")
    assert merged["absent"] == {"tests/test_a.py": ["tests/late.py", "tests/one.py", "tests/two.py"]}
    assert dep_manifest.unpack(json.loads(json.dumps(dep_manifest.pack(merged))))["absent"] == merged["absent"]


@pytest.mark.feature("lab-verdict-outside-to-manifest")
def test_a_change_to_a_file_a_test_opened_outside_its_record_invalidates_that_test() -> None:
    manifest = {
        "units": [],
        "tests": {
            "tests/test_a.py::test_one": {"units": [], "files": [], "escapes": False, "outside": ["docs/a.md"]},
            "tests/test_b.py::test_two": {"units": [], "files": ["docs/a.md"], "escapes": False},
            "tests/test_c.py::test_three": {"units": [], "files": [], "escapes": False},
        },
    }
    hit = {"tests/test_a.py::test_one", "tests/test_b.py::test_two"}
    assert dep_manifest.invalidated(manifest, [("docs/a.md", "a", "b")]) == (hit, None)
    assert dep_manifest.invalidated(manifest, [("docs/other.md", "a", "b")]) == (set(), None)


def test_a_source_change_invalidates_the_tests_that_read_it_as_data():
    manifest = {
        "units": [],
        "tests": {
            "tests/test_reader.py::test_scan": {"units": [], "files": ["hooks/scanned.py"], "escapes": False},
            "tests/test_other.py::test_other": {"units": [], "files": [], "escapes": False},
        },
    }
    changed: list[tuple[str, str | None, str | None]] = [("hooks/scanned.py", "VALUE = 1\n", "VALUE = 2\n")]
    assert dep_manifest.invalidated(manifest, changed)[0] == {"tests/test_reader.py::test_scan"}


def test_changes_read_both_sides_of_a_git_diff(tmp_path):
    def git(*args):
        subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True)

    git("init", "-q")
    (tmp_path / "hooks").mkdir()
    (tmp_path / "hooks" / "sample.py").write_text(SOURCE)
    (tmp_path / "notes.md").write_text("a")
    git("add", ".")
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base")
    (tmp_path / "hooks" / "sample.py").write_text(SOURCE.replace("value * 2", "value * 3"))
    (tmp_path / "notes.md").write_text("b")
    git("add", ".")
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "head")
    found = dep_manifest.changes(tmp_path, "HEAD^1", "HEAD")
    assert found == [
        ("hooks/sample.py", SOURCE, SOURCE.replace("value * 2", "value * 3")),
        ("notes.md", None, None),
    ]


def test_the_inputs_plugin_records_opened_files_and_escapes(tmp_path):
    (tmp_path / "data.txt").write_text("x")
    (tmp_path / "shared.txt").write_text("x")
    (tmp_path / "test_sample.py").write_text(
        "import subprocess, sys\nfrom pathlib import Path\n"
        "SHARED = open('shared.txt').read()\n"
        "def test_reads():\n    open(Path('data.txt')).read()\n"
        "def test_spawns():\n    subprocess.run([sys.executable, '-c', 'pass'], check=True)\n"
        "import pytest\n"
        "@pytest.fixture(scope='session')\n"
        "def server():\n    subprocess.run(['true'], check=True)\n"
        "def test_first(server):\n    pass\n"
        "def test_second(server):\n    pass\n"
    )
    out = tmp_path / "inputs"
    subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "tests.dep_inputs", "-p", "no:cacheprovider", "test_sample.py"],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(ROOT), "DEP_INPUTS_DIR": str(out), "PYTEST_ADDOPTS": ""},
        check=True,
        capture_output=True,
    )
    lines = [json.loads(line) for report in out.glob("*.jsonl") for line in report.read_text().splitlines()]
    fixture = ["subprocess.Popen:true", "test_sample.py", True]
    assert sorted(lines, key=lambda line: line["test"]) == [
        {"test": "test_sample.py::test_first", "files": ["shared.txt"], "escapes": True, "reasons": [fixture]},
        {"test": "test_sample.py::test_reads", "files": ["data.txt", "shared.txt"], "escapes": False},
        {"test": "test_sample.py::test_second", "files": ["shared.txt"], "escapes": True, "reasons": [fixture]},
        {"test": "test_sample.py::test_spawns", "files": ["shared.txt"], "escapes": False},
    ]


def test_the_inputs_plugin_records_files_a_child_process_reads_for_its_test_only(tmp_path):
    (tmp_path / "child.txt").write_text("x")
    (tmp_path / "test_sample.py").write_text(
        "import subprocess, sys\n"
        "def test_child_reads():\n"
        "    subprocess.run([sys.executable, '-c', \"open('child.txt').read()\"], env={}, check=True)\n"
        "def test_child_reads_nothing():\n"
        "    subprocess.run([sys.executable, '-c', 'pass'], env={}, check=True)\n"
    )
    out = tmp_path / "inputs"
    subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "tests.dep_inputs", "-p", "no:cacheprovider", "test_sample.py"],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(ROOT), "DEP_INPUTS_DIR": str(out), "PYTEST_ADDOPTS": ""},
        check=True,
        capture_output=True,
    )
    lines = [json.loads(line) for report in out.glob("*.jsonl") for line in report.read_text().splitlines()]
    assert sorted(lines, key=lambda line: line["test"]) == [
        {"test": "test_sample.py::test_child_reads", "files": ["child.txt"], "escapes": False},
        {"test": "test_sample.py::test_child_reads_nothing", "files": [], "escapes": False},
    ]
    name = hashlib.sha256(str(out / "children").encode()).hexdigest()[:16]
    assert not (Path(sysconfig.get_path("purelib")) / f"agentihooks-dep-inputs-{name}.pth").exists()


def test_the_inputs_plugin_records_python_files_a_child_process_reads_as_data_and_imports(tmp_path):
    (tmp_path / "source.py").write_text("VALUE = 1\n")
    (tmp_path / "helper.py").write_text("VALUE = 2\n")
    (tmp_path / "test_sample.py").write_text(
        "import subprocess, sys\n"
        "def test_child_reads_source():\n"
        "    subprocess.run([sys.executable, '-c', \"open('source.py').read()\"], env={}, check=True)\n"
        "def test_child_imports_helper():\n"
        "    subprocess.run([sys.executable, '-c', 'import helper'], cwd='.', env={}, check=True)\n"
    )
    out = tmp_path / "inputs"
    subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "tests.dep_inputs", "-p", "no:cacheprovider", "test_sample.py"],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(ROOT), "DEP_INPUTS_DIR": str(out), "PYTEST_ADDOPTS": ""},
        check=True,
        capture_output=True,
    )
    lines = [json.loads(line) for report in out.glob("*.jsonl") for line in report.read_text().splitlines()]
    assert {line["test"]: line["files"] for line in lines} == {
        "test_sample.py::test_child_reads_source": ["source.py"],
        "test_sample.py::test_child_imports_helper": ["helper.py"],
    }


def test_the_coverage_shards_record_per_test_contexts_and_inputs():
    run = _step("unit", "Run tests")
    coverage_options = run["env"]["PYTEST_ADDOPTS"].split("||")[0]
    assert "--cov-context=test" in coverage_options
    assert "-p tests.dep_inputs" in coverage_options
    assert "dep-inputs" in run["env"]["DEP_INPUTS_DIR"].split("||")[0]
    assert "dep-inputs/" in _step("unit", "Upload coverage")["with"]["path"]


def test_the_manifest_job_builds_and_uploads_it_beside_sonar_and_nothing_caches_it() -> None:
    job = _job("dep-manifest")
    assert set(job["needs"]) == {"unit", "admission"}
    assert "sonar" not in job["needs"]
    assert "github.event_name == 'workflow_dispatch'" in job["if"]
    steps = [step.get("name") for step in job["steps"]]
    assert (
        steps.index("Install PyYAML")
        < steps.index("Download the shards' parts")
        < steps.index("Build the test dependency manifest")
        < steps.index("Upload the test dependency manifest")
    )
    download = _step("dep-manifest", "Download the shards' parts")["with"]
    assert download == {"pattern": "dep-part-3.12-*", "path": ".dep-parts"}
    build = _step("dep-manifest", "Build the test dependency manifest")
    assert "python -m scripts.dep_manifest merge --parts .dep-parts" in build["run"]
    assert '--out "$RUNNER_TEMP/dep-manifest/manifest.json"' in build["run"]
    upload = _step("dep-manifest", "Upload the test dependency manifest")
    assert upload["with"]["name"] == "dep-manifest"
    assert upload["with"]["path"] == "${{ runner.temp }}/dep-manifest/manifest.json"
    sonar = [step.get("name") for step in _job("sonar")["steps"]]
    assert not any("dependency manifest" in (name or "") for name in sonar)
    assert not any("cache/save" in step.get("uses", "") for step in job["steps"] + _job("sonar")["steps"])


@pytest.mark.feature("manifest-shard-parts")
def test_each_gate_shard_hands_over_its_part_and_a_green_suite_needs_every_part() -> None:
    build = _step("unit", "Build this shard's part of the test dependency manifest")
    upload = _step("unit", "Upload this shard's part of the test dependency manifest")
    gate = "matrix.python-version == '3.12' && github.event_name == 'workflow_dispatch'"
    ran = "(failure() && steps.tests.outputs.status == '1' && steps.carry.outcome != 'failure')"
    assert build["if"] == upload["if"] == f"{gate} && (success() || {ran})"
    assert _step("unit", "Run tests")["id"] == "tests"
    assert "continue-on-error" not in build and "continue-on-error" not in upload
    assert upload["with"]["name"] == "dep-part-${{ matrix.python-version }}-${{ matrix.shard }}"
    assert upload["with"]["path"] == "${{ runner.temp }}/dep-part/part.json"
    assert upload["with"]["if-no-files-found"] == "error"
    merge = _step("dep-manifest", "Build the test dependency manifest")
    assert merge["env"]["LEAST"] == len(UNIT_JOBS)
    assert merge["env"]["UNIT"] == "${{ needs.unit.result }}"
    assert merge["env"]["GRADED"] == build["env"]["GRADED"]
    assert '--least "$LEAST"' in merge["run"]


@pytest.mark.feature("manifest-build-storage")
def test_the_manifest_job_preserves_records_and_releases_coverage(tmp_path: Path) -> None:
    first = "tests/test_fixture.py::test_first"
    second = "tests/test_fixture.py::test_second"
    merged = tmp_path / "merged"
    databases: list[Path] = []

    def run(step: dict[str, Any], folder: Path, **env: str) -> None:
        result = subprocess.run(
            ["bash", "-e", "-o", "pipefail", "-c", step["run"]],
            cwd=folder,
            env={
                **os.environ,
                "PYTHONPATH": str(ROOT),
                "RUNNER_TEMP": str(folder / "runner"),
                "GITHUB_OUTPUT": str(folder / "output"),
                **env,
            },
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stdout + result.stderr

    def measure(source: Path, database: Path, context: str, line: int) -> None:
        database.parent.mkdir(exist_ok=True)
        data = CoverageData(str(database))
        data.set_context(context)
        data.add_arcs({str(source): [(-1, line), (line, -1)]})
        data.write()
        databases.append(database)

    for number, own, reused, read in [
        (1, f"{first}|run", None, "docs/input.json"),
        (2, "", second, None),
        (3, f"{first}|run", None, "docs/other.json"),
    ]:
        shard = tmp_path / f"shard-{number}"
        source = shard / "hooks" / "sample.py"
        source.parent.mkdir(parents=True)
        source.write_text("def double(value):\n    return value * 2\n\n\ndef increment(value):\n    return value + 1\n")
        config = shard / ".github" / "coverage" / "coverage.ini"
        config.parent.mkdir(parents=True)
        config.write_text((ROOT / ".github" / "coverage" / "coverage.ini").read_text())
        measure(source, shard / ".coverage", own, 2 if own else 1)
        if reused:
            measure(source, shard / "reused-coverage" / ".coverage", f"{reused}|run", 6)
        if read:
            (shard / "dep-inputs").mkdir()
            line = json.dumps({"test": first, "files": [read], "escapes": False})
            (shard / "dep-inputs" / "inputs.jsonl").write_text(line + "\n")
        build = _step("unit", "Build this shard's part of the test dependency manifest")
        run(build, shard, GRADED="fixture", ENVIRONMENT=f"venv-day-{number}")
        part = merged / ".dep-parts" / f"dep-part-3.12-{number}" / "part.json"
        part.parent.mkdir(parents=True)
        part.write_bytes((shard / "runner" / "dep-part" / "part.json").read_bytes())
    merge = _step("dep-manifest", "Build the test dependency manifest")
    run(merge, merged, LEAST="3", UNIT="success", GRADED="fixture", ENVIRONMENT="py3.12-fixture")
    expected = {
        "version": 2,
        "commit": "fixture",
        "environment": "py3.12-fixture",
        "units": ["hooks/sample.py::double", "hooks/sample.py::increment"],
        "loading": [],
        "loaded": {"tests/test_fixture.py": None},
        "tests": {
            first: {"units": [0], "files": ["docs/input.json", "docs/other.json"], "escapes": False},
            second: {"units": [1], "files": [], "escapes": False},
        },
        "lines": {first: {"hooks/sample.py": [2]}, second: {"hooks/sample.py": [6]}},
    }
    output = merged / "runner" / "dep-manifest"
    assert (output / "manifest.json").read_text() == json.dumps(expected, separators=(",", ":"))
    assert dep_manifest.unpack(json.loads((output / "packed.json").read_text())) == expected
    assert all(database.is_file() for database in databases), "Later shard steps read the coverage again"
    assert not list(merged.rglob(".coverage*"))


def _shard_part(
    root: Path, name: str, contexts: dict[str, list[tuple[int, int]]], reports: list[dict[str, Any]]
) -> tuple[Path, Path]:
    """Write one shard's coverage of the sample source and its input reports; return both files."""
    folder = root / name
    folder.mkdir()
    data = CoverageData(basename=str(folder / ".coverage"))
    for context, arcs in contexts.items():
        data.set_context(context)
        data.add_arcs({str(root / "hooks" / "sample.py"): arcs})
    data.write()
    report = folder / "inputs.jsonl"
    report.write_text("".join(json.dumps(line) + "\n" for line in reports))
    return folder / ".coverage", report


@pytest.mark.feature("manifest-shard-parts")
def test_merged_shard_parts_equal_one_build_over_the_coverage_of_every_shard(tmp_path: Path) -> None:
    (tmp_path / "hooks").mkdir()
    (tmp_path / "hooks" / "sample.py").write_text(SOURCE)
    both, spawn, system = "t::both", ["subprocess.Popen", "tests/conftest.py", True], ["os.system", "hooks/b.py", False]
    shards = [
        _shard_part(
            tmp_path,
            "one",
            {"": [(-1, 1), (1, 3), (3, -1), (-19, 20), (20, -19)], f"{both}|run": [(-6, 7), (7, -6)]},
            [
                {"test": both, "files": ["b", "c"], "escapes": True, "reasons": [spawn]},
                {"test": "t::known", "files": [], "escapes": True, "reasons": [system]},
            ],
        ),
        _shard_part(
            tmp_path,
            "two",
            {
                "": [(-6, 7), (7, -6)],
                f"{both}|run": [(-13, 14), (14, 17), (17, -13)],
                "t::alone|setup": [(-14, 15), (15, -14)],
            },
            [
                {"test": both, "files": ["a", "b"], "escapes": False, "reasons": [system, spawn]},
                {"test": "t::known", "files": ["d"], "escapes": False},
            ],
        ),
    ]
    whole = CoverageData(basename=str(tmp_path / ".coverage"))
    for database, _ in shards:
        shard = CoverageData(basename=str(database))
        shard.read()
        whole.update(shard)
    whole.write()
    expected = dep_manifest.build(tmp_path / ".coverage", [report for _, report in shards], tmp_path, "abc", "env")
    parts = [dep_manifest.build(database, [report], tmp_path, "abc", "env") for database, report in shards]
    sent = [dep_manifest.unpack(json.loads(json.dumps(dep_manifest.pack(part)))) for part in parts]
    merged = dep_manifest.merge(sent, "abc", "env")
    assert merged == expected
    assert list(merged["tests"]) == list(expected["tests"])
    assert parts[0]["units"] != parts[1]["units"] != expected["units"]
    assert expected["tests"][both]["files"] == ["a", "b", "c"] and expected["loading"]


PART: dict[str, Any] = {
    "version": 2,
    "commit": "c",
    "environment": "e",
    "units": ["hooks/a.py::f"],
    "loading": [],
    "loaded": {"t": ["t"]},
    "tests": {"t": {"units": [0], "files": ["x"], "escapes": False}},
    "lines": {},
}
UNREAD = {"t": {"units": [0], "files": [], "escapes": False}}


@pytest.mark.feature("manifest-shard-parts")
@pytest.mark.parametrize(
    ("parts", "least", "error"),
    [
        ([], 1, "0 of 1 parts of the dependency manifest"),
        ([PART], 2, "1 of 2 parts of the dependency manifest"),
        ([PART, {**PART, "commit": "other"}], 2, "names another commit than c"),
        ([{**PART, "tests": UNREAD}], 1, "No part of the dependency manifest holds the input reports of a test"),
        ([{**PART, "tests": {}}], 1, "No part of the dependency manifest holds the input reports of a test"),
        ([PART, {**PART, "tests": {}, "environment": "next-day"}], 2, ""),
    ],
    ids=["none", "too-few", "commits", "no-inputs", "no-tests", "one-shard-reused-every-test"],
)
def test_the_merge_command_refuses_parts_that_make_no_whole_record(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], parts: list[dict[str, Any]], least: int, error: str
) -> None:
    folder = tmp_path / "parts"
    folder.mkdir()
    for number, part in enumerate(parts):
        (folder / f"{number}.json").write_text(json.dumps(dep_manifest.pack(part)))
    out, packed = tmp_path / "manifest.json", tmp_path / "packed.json"
    argv = ["merge", "--parts", str(folder), "--least", str(least), "--commit", "c", "--environment", "e"]
    assert dep_manifest.main([*argv, "--out", str(out), "--packed", str(packed)]) == bool(error)
    captured = capsys.readouterr()
    assert error in captured.err and out.exists() == packed.exists() == (not error)
    if not error:
        assert json.loads(out.read_text()) == dep_manifest.unpack(json.loads(packed.read_text())) == PART
        assert captured.out == "Dependency manifest: 1 tests, 1 units, 0 escape\n"


@pytest.mark.feature("manifest-shard-parts")
@pytest.mark.parametrize(
    ("unit", "count", "code", "stored"),
    [
        ("success", 20, 0, True),
        ("failure", 20, 0, True),
        ("failure", 13, 0, False),
        ("cancelled", 0, 0, False),
        ("success", 19, 1, False),
        ("skipped", 0, 1, False),
    ],
    ids=["green", "red-for-a-test", "lost-runners", "no-part", "green-without-a-part", "skipped"],
)
def test_a_gate_stores_its_record_only_when_every_shard_gave_its_part(
    tmp_path: Path, unit: str, count: int, code: int, stored: bool
) -> None:
    for number in range(count):
        part = tmp_path / ".dep-parts" / f"dep-part-3.12-{number + 1}" / "part.json"
        part.parent.mkdir(parents=True)
        part.write_text(json.dumps(dep_manifest.pack(PART)))
    step, output = _step("dep-manifest", "Build the test dependency manifest"), tmp_path / "output"
    output.touch()
    given = {"UNIT": unit, "LEAST": str(step["env"]["LEAST"]), "GRADED": "c", "ENVIRONMENT": "e"}
    paths = {"PYTHONPATH": str(ROOT), "RUNNER_TEMP": str(tmp_path / "runner"), "GITHUB_OUTPUT": str(output)}
    result = subprocess.run(
        ["bash", "-e", "-o", "pipefail", "-c", step["run"]],
        cwd=tmp_path,
        env={**os.environ, **paths, **given},
        capture_output=True,
        text=True,
    )
    assert result.returncode == code, result.stdout + result.stderr
    assert output.read_text() == ("stored=true\n" if stored else "")
    assert (tmp_path / "runner" / "dep-manifest" / "packed.json").is_file() == stored
    said = f"::warning::{count} of 20 unit shards gave their part of the test dependency manifest"
    assert (said in result.stdout) == (not stored and not code)
    for name in ("Upload the test dependency manifest", "Upload the packed test dependency manifest"):
        assert _step("dep-manifest", name)["if"] == f"steps.{step['id']}.outputs.stored == 'true'"


@pytest.mark.feature("manifest-shard-parts")
def test_a_shard_that_reused_every_test_still_builds_its_empty_part(tmp_path: Path) -> None:
    database, _ = _shard_part(tmp_path, "shard", {"": [(-1, 1), (1, -1)]}, [])
    packed = tmp_path / "part.json"
    argv = ["build", "--coverage", str(database), "--inputs", str(tmp_path / "none"), "--root", str(tmp_path)]
    argv += ["--commit", "c", "--environment", "e", "--out", str(tmp_path / "m.json"), "--packed", str(packed)]
    assert dep_manifest.main(argv) == 1
    assert dep_manifest.main([*argv, "--partial"]) == 0
    assert dep_manifest.unpack(json.loads(packed.read_text()))["tests"] == {}


@pytest.mark.parametrize("torn", ["", "line"])
def test_a_torn_shard_download_is_caught_and_downloaded_again_before_the_build(tmp_path: Path, torn: str) -> None:
    steps = _job("dep-manifest")["steps"]
    names = [step.get("name") for step in steps]
    check = _step("dep-manifest", "Check the downloaded parts")
    again = _step("dep-manifest", "Download torn parts again")
    assert (
        names.index("Download the shards' parts, attempt 2")
        < names.index(check["name"])
        < names.index(again["name"])
        < names.index("Build the test dependency manifest")
    )
    assert check["continue-on-error"] is True
    assert again["if"] == f"steps.{check['id']}.outcome == 'failure'"
    assert again["with"] == _step("dep-manifest", "Download the shards' parts")["with"]
    final = _step("dep-manifest", "Check the parts downloaded again")
    assert names.index("Download torn parts again, attempt 2") < names.index(final["name"])
    assert names.index(final["name"]) < names.index("Build the test dependency manifest")
    assert final["if"] == again["if"]
    assert final["run"] == check["run"]
    assert "continue-on-error" not in final
    part = tmp_path / ".dep-parts" / "dep-part-3.12-7" / "part.json"
    part.parent.mkdir(parents=True)
    text = json.dumps({"version": 2, "tests": {}})
    part.write_text(text[:9] if torn else text)
    result = subprocess.run(
        [check["shell"], "-e", "-c", check["run"]],
        cwd=tmp_path,
        env=dict(os.environ, PYTHONPATH=str(ROOT)),
        capture_output=True,
        text=True,
    )
    assert (result.returncode == 0) is (torn == ""), result.stdout + result.stderr


def test_the_coverage_baseline_carries_no_dependency_manifest_step():
    baseline = _job("coverage-baseline")["steps"]
    assert not any("dependency manifest" in step.get("name", "") for step in baseline)
    assert not any("dep-manifest" in str(step.get("with", {})) for step in baseline)


def test_the_gate_and_stage_budget_wait_for_the_manifest_job():
    for name in ("gate-required", "stage-budget"):
        assert "dep-manifest" in _job(name)["needs"]


def test_the_plan_reuses_every_test_the_change_left_valid_without_its_group_suffix():
    manifest = {
        "commit": "c" * 40,
        "units": ["hooks/sample.py::double", "hooks/sample.py::<module>"],
        "tests": {
            "tests/test_a.py::test_double@serial": {"units": [0, 1], "files": [], "escapes": False},
            "tests/test_b.py::test_module": {"units": [1], "files": [], "escapes": False},
            "tests/test_c.py::test_spawn[x@y]": {"units": [], "files": [], "escapes": True},
        },
    }
    planted = [("hooks/sample.py", SOURCE, SOURCE.replace("value * 2", "value * 3"))]
    assert dep_manifest.plan(manifest, planted, "41") == {
        "run": "41",
        "commit": "c" * 40,
        "global": None,
        "invalidated": 2,
        "tests": ["tests/test_b.py::test_module"],
    }
    assert dep_manifest.plan(manifest, [], "41")["tests"] == [
        "tests/test_a.py::test_double",
        "tests/test_b.py::test_module",
        "tests/test_c.py::test_spawn[x@y]",
    ]
    assert dep_manifest.plan(manifest, [(".github/workflows/test.yml", None, None)], "41")["tests"] == []


@pytest.mark.feature("test-plan-stops-once-nothing-is-left")
def test_the_plan_asks_for_the_readers_of_changed_names_only_while_a_test_is_left() -> None:
    manifest: dict[str, Any] = {
        "commit": "c" * 40,
        "units": ["hooks/sample.py::double"],
        "tests": {"tests/test_a.py::test_double": {"units": [0], "files": [], "escapes": False}},
    }
    planted: list[tuple[str, str | None, str | None]] = [
        ("hooks/sample.py", SOURCE, SOURCE.replace("value * 2", "value * 3"))
    ]
    asked: list[bool] = []

    def readers() -> set[str]:
        asked.append(True)
        return {"tests/test_b.py::test_left"}

    assert dep_manifest.plan(manifest, planted, "41", readers)["invalidated"] == 1
    assert asked == []
    for name in ("left", "kept"):
        manifest["tests"][f"tests/test_b.py::test_{name}"] = {"units": [], "files": [], "escapes": False}
    chosen = dep_manifest.plan(manifest, planted, "41", readers)
    assert asked == [True]
    assert (chosen["invalidated"], chosen["tests"]) == (2, ["tests/test_b.py::test_kept"])


@pytest.mark.feature("test-plan-stops-once-nothing-is-left")
@pytest.mark.parametrize(("left", "asks"), [(1, False), (2, True)])
def test_the_plan_runs_the_last_tests_under_one_percent_and_follows_no_name_for_them(left: int, asks: bool) -> None:
    tests: dict[str, Any] = {
        f"tests/test_a.py::test_{n}": {"units": [0] if n >= left else [], "files": [], "escapes": False}
        for n in range(200)
    }
    manifest: dict[str, Any] = {"commit": "c" * 40, "units": ["hooks/sample.py::double"], "tests": tests}
    changed: list[tuple[str, str | None, str | None]] = [
        ("hooks/sample.py", SOURCE, SOURCE.replace("value * 2", "value * 3"))
    ]
    asked: list[bool] = []

    def readers() -> set[str]:
        asked.append(True)
        return {"tests/test_a.py::test_0"}

    chosen = dep_manifest.plan(manifest, changed, "41", readers)
    assert asked == [True] * asks
    assert (chosen["invalidated"], chosen["tests"]) == ((199, ["tests/test_a.py::test_1"]) if asks else (200, []))


@pytest.mark.feature("test-plan-stops-once-nothing-is-left")
def test_a_changed_file_the_record_holds_no_unit_of_is_not_compared(monkeypatch: pytest.MonkeyPatch) -> None:
    compared: list[str | None] = []

    def units(old: str | None, new: str | None) -> set[str]:
        compared.append(new)
        return {"double"}

    monkeypatch.setattr(dep_manifest, "changed_units", units)
    changed: list[tuple[str, str | None, str | None]] = [
        ("tests/test_a.py", "", "other"),
        ("hooks/sample.py", "", "recorded"),
        ("hooks/sample.sh", "", "shell"),
    ]
    held = ["hooks/other.py::double", "hooks/sample.py::double", "hooks/sample.py::halve", "hooks/sample.sh::double"]
    assert dep_manifest.affected_units(held, changed) == {1}
    assert compared == ["recorded"]


@pytest.fixture
def bounded() -> Iterator[None]:
    """Raise TimeoutError in a test still running after five seconds, with no timeout plugin loaded."""

    def expire(signum: int, frame: FrameType | None) -> None:
        raise TimeoutError("the test ran past its five second bound")

    previous = signal.signal(signal.SIGALRM, expire)
    signal.setitimer(signal.ITIMER_REAL, 5)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


@pytest.mark.parametrize("path", [".github/workflows/swarm-smoke.yml", ".github/workflows/test.yml"])
@pytest.mark.usefixtures("bounded")
def test_a_workflow_only_plant_reuses_unrelated_tests_and_a_graded_plant_runs_its_tests(path):
    manifest = {
        "version": 2,
        "commit": "c" * 40,
        "units": ["hooks/sample.py::double", "hooks/sample.py::<module>"],
        "tests": {
            "tests/test_workflow.py::test_workflow": {"units": [], "files": [path], "escapes": False},
            "tests/test_math.py::test_double": {"units": [0, 1], "files": [], "escapes": False},
            "tests/test_other.py::test_other": {"units": [], "files": [], "escapes": False},
        },
    }
    old = "jobs:\n  unit:\n    steps: []\n  split:\n    steps: []\n  lint:\n    name: before\n"
    new = old.replace("name: before", "name: after")
    chosen = dep_manifest.plan(manifest, [(path, old, new)], "41")
    assert chosen == {
        "run": "41",
        "commit": "c" * 40,
        "global": None,
        "invalidated": 1,
        "tests": ["tests/test_math.py::test_double", "tests/test_other.py::test_other"],
    }
    graded = [("hooks/sample.py", SOURCE, SOURCE.replace("value * 2", "value * 3"))]
    assert dep_manifest.plan(manifest, graded, "41")["tests"] == [
        "tests/test_other.py::test_other",
        "tests/test_workflow.py::test_workflow",
    ]


@pytest.mark.feature("mutation-stats-resource-reads")
@pytest.mark.parametrize("operation", ["stat", "lstat"])
def test_directory_metadata_avoids_fixture_attribution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    from unittest.mock import Mock

    from tests.dep_inputs import DepInputs

    directory = tmp_path / "nested"
    directory.mkdir()
    recorder = DepInputs(tmp_path / "inputs", tmp_path)
    owners = Mock(wraps=recorder.fixture_owners)
    monkeypatch.setattr(recorder, "fixture_owners", owners)
    perform = Mock(wraps=getattr(os, operation))
    for _ in range(40):
        assert isinstance(recorder.metadata(perform, directory), os.stat_result)
    if report := os.environ.get("PROOF_REPORT_DIR"):
        Path(report).mkdir(parents=True, exist_ok=True)
        (Path(report) / f"directory-metadata-{operation}.json").write_text(
            json.dumps({"operations": perform.call_count, "attributions": owners.call_count})
        )
    assert perform.call_count == 40
    assert owners.call_count == 0
    assert recorder.current[0] == set()


@pytest.mark.feature("mutation-stats-resource-reads")
@pytest.mark.parametrize("operation", ["stat", "lstat", "access"])
def test_file_metadata_preserves_its_result_and_attribution(tmp_path: Path, operation: str) -> None:
    from unittest.mock import Mock

    from tests.dep_inputs import DepInputs

    resource = tmp_path / "resource.json"
    resource.write_text("{}")
    recorder = DepInputs(tmp_path / "inputs", tmp_path)
    arguments = (os.R_OK,) if operation == "access" else ()
    expected = getattr(os, operation)(resource, *arguments)
    perform = Mock(return_value=expected)
    assert recorder.metadata(perform, resource, *arguments) is expected
    perform.assert_called_once_with(resource, *arguments)
    assert recorder.current[0] == {str(resource)}


@pytest.mark.feature("mutation-stats-resource-reads")
@pytest.mark.parametrize("operation", ["stat", "lstat"])
def test_failed_metadata_keeps_attribution_and_the_original_exception(tmp_path: Path, operation: str) -> None:
    from unittest.mock import Mock

    from tests.dep_inputs import DepInputs

    resource = tmp_path / "missing.json"
    recorder = DepInputs(tmp_path / "inputs", tmp_path)
    error = FileNotFoundError(operation)
    perform = Mock(side_effect=error)
    with pytest.raises(FileNotFoundError) as caught:
        recorder.metadata(perform, resource)
    assert caught.value is error
    perform.assert_called_once_with(resource)
    assert recorder.current[0] == {str(resource), f"{tmp_path}/"}


@pytest.mark.feature("mutation-stats-resource-reads")
@pytest.mark.parametrize("operation", ["stat", "lstat"])
@pytest.mark.parametrize("fails", [False, True])
def test_directory_descriptor_metadata_keeps_its_escape(tmp_path: Path, operation: str, fails: bool) -> None:
    from unittest.mock import Mock

    from tests.dep_inputs import DepInputs

    recorder = DepInputs(tmp_path / "inputs", tmp_path)
    expected = getattr(os, operation)(tmp_path)
    error = FileNotFoundError(operation)
    perform = Mock(side_effect=error) if fails else Mock(return_value=expected)
    if fails:
        with pytest.raises(FileNotFoundError) as caught:
            recorder.metadata(perform, "nested", dir_fd=123)
        assert caught.value is error
    else:
        assert recorder.metadata(perform, "nested", dir_fd=123) is expected
    perform.assert_called_once_with("nested", dir_fd=123)
    assert {reason[0] for reason in recorder.current[1]} == {"metadata.dir_fd"}


@pytest.mark.feature("mutation-stats-resource-reads")
@pytest.mark.parametrize("operation", ["stat", "lstat", "access"])
def test_directory_symlink_metadata_preserves_operation_semantics(tmp_path: Path, operation: str) -> None:
    from unittest.mock import Mock

    from tests.dep_inputs import DepInputs

    directory = tmp_path / "nested"
    directory.mkdir()
    link = tmp_path / "linked"
    link.symlink_to(directory, target_is_directory=True)
    recorder = DepInputs(tmp_path / "inputs", tmp_path)
    arguments = (os.R_OK,) if operation == "access" else ()
    expected = getattr(os, operation)(link, *arguments)
    perform = Mock(return_value=expected)
    assert recorder.metadata(perform, link, *arguments) is expected
    perform.assert_called_once_with(link, *arguments)
    assert recorder.current[0] == (set() if operation == "stat" else {str(link)})


def _recorded_inputs(root: Path, modules: list[str], plugin: str = "tests.dep_inputs") -> list[dict]:
    out = root / "inputs"
    done = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", plugin, "-p", "no:cacheprovider", *modules],
        cwd=root,
        env={**os.environ, "PYTHONPATH": str(ROOT), "DEP_INPUTS_DIR": str(out), "PYTEST_ADDOPTS": ""},
        check=False,
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    return [json.loads(line) for report in out.glob("*.jsonl") for line in report.read_text().splitlines()]


@pytest.mark.feature("mutation-stats-resource-reads")
def test_child_audit_registration_does_not_repeat_writes_inside_the_test(tmp_path: Path) -> None:
    (tmp_path / "feature-map.json").write_text("map")
    (tmp_path / "test_sample.py").write_text(
        "from pathlib import Path\nimport subprocess, sys\n"
        "def test_child(monkeypatch):\n"
        "    def denied(*args, **kwargs):\n        raise AssertionError('write outside the test')\n"
        "    monkeypatch.setattr(Path, 'write_text', denied)\n"
        "    subprocess.run([sys.executable, '-c', \"from pathlib import Path; Path('feature-map.json').read_text()\"], check=True)\n"
    )
    rows = _recorded_inputs(tmp_path, ["test_sample.py"])
    assert rows[0]["files"] == ["feature-map.json"]
    assert rows[0]["escapes"] is False


@pytest.mark.feature("mutation-stats-resource-reads")
@pytest.mark.parametrize("scope", ["function", "module", "session"])
def test_fixture_child_registration_runs_outside_application_setup_and_finalizers(tmp_path: Path, scope: str) -> None:
    (tmp_path / "setup.json").write_text("setup")
    (tmp_path / "teardown.json").write_text("teardown")
    (tmp_path / "test_sample.py").write_text(
        "from pathlib import Path\nimport subprocess, sys, pytest\n"
        "def guard(event, args):\n"
        "    if event == 'open' and args[1] and set(str(args[1])) & set('wax'):\n"
        "        frame = sys._getframe(1)\n"
        "        while frame is not None:\n"
        "            if frame.f_code.co_name == 'child':\n"
        "                raise AssertionError('audit callback wrote inside application code')\n"
        "            frame = frame.f_back\n"
        "sys.addaudithook(guard)\n"
        "def child(resource):\n"
        "    subprocess.run([sys.executable, '-c', f'from pathlib import Path; Path({resource!r}).read_text()'], check=True)\n"
        f"@pytest.fixture(scope={scope!r})\n"
        "def resource():\n    child('setup.json')\n    yield\n    child('teardown.json')\n"
        "def test_first(resource):\n    pass\n"
        "def test_second(resource):\n    pass\n"
        "def test_unrelated():\n    pass\n"
    )
    rows = {row["test"]: row for row in _recorded_inputs(tmp_path, ["test_sample.py"])}
    for name in ("test_first", "test_second"):
        assert rows[f"test_sample.py::{name}"]["files"] == ["setup.json", "teardown.json"]
        assert rows[f"test_sample.py::{name}"]["escapes"] is False
    assert rows["test_sample.py::test_unrelated"]["files"] == []
    assert rows["test_sample.py::test_unrelated"]["escapes"] is False


@pytest.mark.feature("mutation-stats-resource-reads")
@pytest.mark.parametrize("scope", ["function", "module", "session"])
def test_fixture_method_patch_does_not_replace_the_recorder_writer(tmp_path: Path, scope: str) -> None:
    (tmp_path / "feature-map.json").write_text("map")
    (tmp_path / "test_sample.py").write_text(
        "from pathlib import Path\nimport subprocess, sys, pytest\n"
        f"@pytest.fixture(scope={scope!r})\n"
        "def guarded():\n"
        "    with pytest.MonkeyPatch.context() as patch:\n"
        "        def denied(*args, **kwargs):\n            raise AssertionError('application writer called')\n"
        "        patch.setattr(Path, 'write_text', denied)\n"
        "        yield\n"
        "def test_child(guarded):\n"
        "    subprocess.run([sys.executable, '-c', \"from pathlib import Path; Path('feature-map.json').read_text()\"], check=True)\n"
        "def test_no_child(guarded):\n    pass\n"
    )
    rows = {row["test"]: row for row in _recorded_inputs(tmp_path, ["test_sample.py"])}
    assert rows["test_sample.py::test_child"]["files"] == ["feature-map.json"]
    assert rows["test_sample.py::test_no_child"]["files"] == []


@pytest.mark.feature("mutation-stats-resource-reads")
def test_fixture_child_routing_does_not_rewrite_registration_per_fixture(tmp_path: Path) -> None:
    (tmp_path / "conftest.py").write_text(
        "import json, sys\nfrom pathlib import Path\n"
        "writes = []\n"
        "def audit(event, args):\n"
        "    if event == 'open' and str(args[0]).endswith('.new') and Path(str(args[0])).parent.name == 'children':\n"
        "        writes.append(str(args[0]))\n"
        "sys.addaudithook(audit)\n"
        "def pytest_sessionfinish():\n    Path('registration-count.json').write_text(json.dumps(len(writes)))\n"
    )
    fixtures = "".join(f"@pytest.fixture\ndef resource_{index}():\n    return {index}\n" for index in range(20))
    arguments = ", ".join(f"resource_{index}" for index in range(20))
    (tmp_path / "test_sample.py").write_text(
        "import pytest\n"
        + fixtures
        + f"def test_first({arguments}):\n    pass\ndef test_second({arguments}):\n    pass\n"
    )
    _recorded_inputs(tmp_path, ["test_sample.py"])
    writes = json.loads((tmp_path / "registration-count.json").read_text())
    if report := os.environ.get("PROOF_REPORT_DIR"):
        Path(report).mkdir(parents=True, exist_ok=True)
        (Path(report) / "fixture-registration-writes.json").write_text(
            json.dumps({"nodes": 2, "fixtures": 40, "writes": writes})
        )
    assert writes == 4


@pytest.mark.feature("mutation-stats-resource-reads")
@pytest.mark.parametrize("environment", ["inherit", "clean", "bytes"])
@pytest.mark.parametrize("second_recorder", [False, True])
def test_cached_fixture_nested_children_keep_their_resource_reads(
    tmp_path: Path, environment: str, second_recorder: bool
) -> None:
    for name in ("setup.json", "teardown.json"):
        (tmp_path / name).write_text(name)
    (tmp_path / "child.py").write_text(
        "import os, subprocess, sys\n"
        "code = f'from pathlib import Path; Path({sys.argv[1]!r}).read_text()'\n"
        "subprocess.run([sys.executable, '-c', code], env={'PATH': os.environ['PATH']}, check=True)\n"
    )
    if second_recorder:
        (tmp_path / "conftest.py").write_text(
            "from pathlib import Path\nfrom tests.dep_inputs import DepInputs\n"
            "other = DepInputs(Path('other-inputs').resolve(), Path.cwd())\n"
            "other.follow_children()\n"
            "other.observe_children()\n"
            "def pytest_sessionfinish():\n"
            "    try:\n"
            "        assert str(Path('setup.json').absolute()) in other.child_reads(other.child_log)\n"
            "        assert str(Path('teardown.json').absolute()) in other.child_reads(other.child_log)\n"
            "    finally:\n        other.pytest_unconfigure(None)\n"
        )
    child_environment = {
        "inherit": "None",
        "clean": "{'PATH': os.environ['PATH']}",
        "bytes": "{b'PATH': os.fsencode(os.environ['PATH'])}",
    }[environment]
    invocation = (
        "    with subprocess.Popen(command, -1, None, None, None, None, None, True, False, None, environment) as process:\n"
        "        assert process.wait() == 0\n"
        if environment == "bytes"
        else "    subprocess.run(command, env=environment, check=True)\n"
    )
    (tmp_path / "test_sample.py").write_text(
        "import inspect, os, subprocess, sys, pytest\n"
        "assert 'env' in inspect.signature(subprocess.Popen.__init__).parameters\n"
        f"def child(name):\n    environment = {child_environment}\n"
        "    before = None if environment is None else environment.copy()\n"
        "    command = [sys.executable, 'child.py', name]\n" + invocation + "    assert environment == before\n"
        "@pytest.fixture(scope='session')\n"
        "def cached():\n    child('setup.json')\n    yield\n    child('teardown.json')\n"
        "def test_first(cached):\n    pass\n"
        "def test_second(cached):\n    pass\n"
        "def test_unrelated():\n    pass\n"
    )
    rows = {row["test"]: row for row in _recorded_inputs(tmp_path, ["test_sample.py"])}
    resources = {"setup.json", "teardown.json"}
    for name in ("test_first", "test_second"):
        assert resources <= set(rows[f"test_sample.py::{name}"]["files"])
    assert not resources.intersection(rows["test_sample.py::test_unrelated"]["files"])


@pytest.mark.feature("mutation-stats-resource-reads")
def test_cached_fixture_system_children_keep_computed_resource_reads(tmp_path: Path) -> None:
    (tmp_path / "computed-input.json").write_text("resource")
    (tmp_path / "test_sample.py").write_text(
        "import os, shlex, sys, pytest\n"
        "@pytest.fixture(scope='session')\n"
        "def cached():\n"
        "    code = \"from pathlib import Path; Path('computed-' + 'input.json').read_text()\"\n"
        "    assert os.system(shlex.quote(sys.executable) + ' -c ' + shlex.quote(code)) == 0\n"
        "def test_first(cached):\n    pass\n"
        "def test_second(cached):\n    pass\n"
        "def test_unrelated():\n    pass\n"
    )
    rows = {row["test"]: row for row in _recorded_inputs(tmp_path, ["test_sample.py"])}
    for name in ("test_first", "test_second"):
        assert "computed-input.json" in rows[f"test_sample.py::{name}"]["files"]
        assert rows[f"test_sample.py::{name}"]["escapes"] is True
    assert "computed-input.json" not in rows["test_sample.py::test_unrelated"]["files"]


@pytest.mark.feature("mutation-stats-resource-reads")
@pytest.mark.parametrize("scope", ["function", "module", "session"])
def test_resource_reads_reach_initial_conftests_and_every_cached_fixture_consumer(tmp_path: Path, scope: str) -> None:
    from tests.dep_inputs import DepInputs

    (tmp_path / "initial.json").write_text("initial")
    (tmp_path / "fixture.json").write_text("fixture")
    (tmp_path / "teardown.json").write_text("teardown")
    (tmp_path / "feature-map.json").write_text("map")
    (tmp_path / "conftest.py").write_text(
        "from pathlib import Path\nimport pytest\n"
        "INITIAL = Path('initial.json').read_text()\n"
        f"@pytest.fixture(scope={scope!r})\n"
        "def shared_resource():\n    yield Path('fixture.json').read_text()\n    assert Path('teardown.json').read_text() == 'teardown'\n"
    )
    (tmp_path / "test_sample.py").write_text(
        "from pathlib import Path\n"
        "def unused_reader():\n    return Path('feature-map.json').read_text()\n"
        "def test_first(shared_resource):\n    assert shared_resource == 'fixture'\n"
        "def test_second(shared_resource):\n    assert shared_resource == 'fixture'\n"
        "def test_nonreader():\n    assert 1 == 1\n"
        "def test_reader():\n    assert unused_reader() == 'map'\n"
    )
    rows = {row["test"]: row for row in _recorded_inputs(tmp_path, ["test_sample.py"], DepInputs.__module__)}
    for name in ("test_first", "test_second"):
        assert rows[f"test_sample.py::{name}"]["files"] == ["fixture.json", "initial.json", "teardown.json"]
    assert rows["test_sample.py::test_nonreader"]["files"] == ["initial.json"]
    assert rows["test_sample.py::test_reader"]["files"] == ["feature-map.json", "initial.json"]
    assert all(not row["escapes"] for row in rows.values())


@pytest.mark.parametrize("shared_import", [None, "helper", "test_reader", "dynamic"])
def test_collection_workflow_inputs_belong_only_to_the_module_that_reads_them(tmp_path, shared_import):
    workflow = tmp_path / ".github" / "workflows" / "smoke.yml"
    workflow.parent.mkdir(parents=True)
    workflow.write_text("name: smoke\n")
    (tmp_path / "test_reader.py").write_text(
        "from pathlib import Path\n"
        "WORKFLOW = Path('.github/workflows/smoke.yml').read_text()\n"
        "def test_reads():\n    assert WORKFLOW == 'name: smoke\\n'\n"
    )
    consumers = []
    if shared_import:
        if shared_import == "helper":
            (tmp_path / "helper.py").write_text(
                "from pathlib import Path\nWORKFLOW = Path('.github/workflows/smoke.yml').read_text()\n"
            )
            (tmp_path / "test_reader.py").write_text(
                "from helper import WORKFLOW\ndef test_reads():\n    assert WORKFLOW == 'name: smoke\\n'\n"
            )
        imported = (
            "import importlib\nWORKFLOW = importlib.import_module('test_reader').WORKFLOW\n"
            if shared_import == "dynamic"
            else f"from {shared_import} import WORKFLOW\n"
        )
        (tmp_path / "test_consumer.py").write_text(
            imported + "def test_cached():\n    assert WORKFLOW == 'name: smoke\\n'\n"
        )
        consumers = ["test_consumer.py"]
    (tmp_path / "test_unrelated.py").write_text("def test_other():\n    assert 2 + 2 == 4\n")
    rows = _recorded_inputs(tmp_path, ["test_reader.py", *consumers, "test_unrelated.py"])
    expected = (
        []
        if not shared_import
        else [
            {
                "test": "test_consumer.py::test_cached",
                "files": [".github/workflows/smoke.yml"],
                "escapes": False,
            }
        ]
    )
    assert sorted(rows, key=lambda row: row["test"]) == expected + [
        {"test": "test_reader.py::test_reads", "files": [".github/workflows/smoke.yml"], "escapes": False},
        {"test": "test_unrelated.py::test_other", "files": [], "escapes": False},
    ]


@pytest.mark.feature("dep-escape-reasons")
def test_each_process_kind_names_the_repository_module_that_started_it_and_whether_a_shared_fixture_carried_it(
    tmp_path: Path,
) -> None:
    (tmp_path / "spawner.py").write_text(
        "import os, subprocess, sys\n"
        "def popen():\n    subprocess.run(['true'], check=True)\n"
        "def system():\n    os.system('true')\n"
        "def posix_spawn():\n"
        "    os.waitpid(os.posix_spawn(sys.executable, [sys.executable, '-c', 'pass'], dict(os.environ)), 0)\n"
        "def fork():\n    pid = os.fork()\n    if pid == 0:\n        os._exit(0)\n    os.waitpid(pid, 0)\n"
    )
    (tmp_path / "conftest.py").write_text(
        "import subprocess\nimport pytest\n"
        "@pytest.fixture(scope='session')\n"
        "def server():\n    subprocess.run(['true'], check=True)\n"
        "@pytest.fixture\n"
        "def fresh():\n    subprocess.run(['true'], check=True)\n"
    )
    (tmp_path / "test_kinds.py").write_text(
        "import spawner\n"
        "def test_popen():\n    spawner.popen()\n"
        "def test_system():\n    spawner.system()\n"
        "def test_posix_spawn():\n    spawner.posix_spawn()\n"
        "def test_fork():\n    spawner.fork()\n"
        "def test_first(server):\n    pass\n"
        "def test_second(server):\n    pass\n"
        "def test_fresh(fresh):\n    pass\n"
        "def test_plain():\n    pass\n"
    )
    rows = {row["test"].split("::")[1]: row for row in _recorded_inputs(tmp_path, ["test_kinds.py"])}
    assert {test: (row["escapes"], row.get("reasons")) for test, row in rows.items()} == {
        "test_popen": (True, [["subprocess.Popen:true", "spawner.py", False]]),
        "test_system": (True, [["os.system", "spawner.py", False]]),
        "test_posix_spawn": (True, [["os.posix_spawn", "spawner.py", False]]),
        "test_fork": (True, [["os.fork", "spawner.py", False]]),
        "test_first": (True, [["subprocess.Popen:true", "conftest.py", True]]),
        "test_second": (True, [["subprocess.Popen:true", "conftest.py", True]]),
        "test_fresh": (True, [["subprocess.Popen:true", "conftest.py", False]]),
        "test_plain": (False, None),
    }


@pytest.mark.feature("dep-escape-reasons")
def test_a_spawn_that_hands_on_the_environment_object_itself_runs_and_is_recorded(tmp_path: Path) -> None:
    (tmp_path / "test_spawn.py").write_text(
        "import os, sys\n"
        "def test_spawn():\n"
        "    child = os.posix_spawn(sys.executable, [sys.executable, '-c', 'pass'], os.environ)\n"
        "    assert os.waitpid(child, 0)[1] == 0\n"
    )
    [row] = _recorded_inputs(tmp_path, ["test_spawn.py"])
    assert (row["escapes"], row.get("reasons")) == (True, [["os.posix_spawn", "test_spawn.py", False]])


@pytest.mark.feature("dep-escape-reasons")
@pytest.mark.parametrize("kind", sorted(ESCAPES))
def test_every_process_event_the_recorder_escapes_on_is_recorded_with_its_kind_and_the_calling_module(
    tmp_path: Path, kind: str
) -> None:
    recorder = DepInputs(tmp_path / "inputs", ROOT)
    recorder.children.mkdir(parents=True)
    item: Any = SimpleNamespace(nodeid="absent.py::test_absent", fixturenames=[])
    protocol = recorder.pytest_runtest_protocol(item, None)
    next(protocol)
    recorder.audit(kind, ())
    next(protocol, None)
    assert [json.loads(line) for line in recorder.finished.read_text().splitlines()] == [
        {
            "test": "absent.py::test_absent",
            "files": [],
            "escapes": True,
            "reasons": [[kind, "tests/test_dep_manifest.py", False]],
        }
    ]


@pytest.mark.feature("dep-escape-reasons")
def test_dynamic_imports_and_collection_spawns_reach_each_importer_named_by_the_module_they_come_from(
    tmp_path: Path,
) -> None:
    (tmp_path / "loader.py").write_text(
        "import importlib\nVALUE = importlib.import_module('js' + 'on'.lower()).__name__\n"
    )
    (tmp_path / "builtin.py").write_text("NAME = __import__('json').__name__\n")
    (tmp_path / "middle.py").write_text("import builtin\nimport loader\n")
    (tmp_path / "boot.py").write_text("import subprocess\nsubprocess.run(['true'], check=True)\n")
    (tmp_path / "test_chain.py").write_text(
        "import middle\ndef test_chain():\n    assert middle.loader.VALUE == middle.builtin.NAME\n"
    )
    (tmp_path / "test_boot.py").write_text("import boot\ndef test_boot():\n    assert boot\n")
    (tmp_path / "test_clean.py").write_text("def test_clean():\n    pass\n")
    rows = _recorded_inputs(tmp_path, ["test_boot.py", "test_chain.py", "test_clean.py"])
    assert sorted(rows, key=lambda row: row["test"]) == [
        {
            "test": "test_boot.py::test_boot",
            "files": [],
            "escapes": True,
            "reasons": [["subprocess.Popen:true", "boot.py", False]],
        },
        {
            "test": "test_chain.py::test_chain",
            "files": [],
            "escapes": True,
            "reasons": [["__import__", "builtin.py", False], ["importlib", "loader.py", False]],
        },
        {"test": "test_clean.py::test_clean", "files": [], "escapes": False},
    ]


@pytest.mark.parametrize("layout", ["module", "package", "runtime"])
def test_files_a_module_reads_while_imported_during_collection_belong_only_to_its_importers(
    tmp_path: Path, layout: str
) -> None:
    (tmp_path / "page.js").write_text("x")
    reader = "from pathlib import Path\ndef digest():\n    return Path(__file__).with_name('page.js').read_text()\n"
    if layout == "package":
        (tmp_path / "pkg").mkdir()
        (tmp_path / "pkg" / "__init__.py").write_text(
            reader.replace("with_name(", "parent.with_name(") + "DIGEST = digest()\n"
        )
        (tmp_path / "pkg" / "other.py").write_text("from pkg import DIGEST\n")
        (tmp_path / "pkg" / "sub.py").write_text("def f():\n    return 1\n")
        (tmp_path / "side.txt").write_text("x")
        (tmp_path / "side.py").write_text("from pathlib import Path\nSIDE = Path('side.txt').read_text()\n")
        imports = ("from pkg.other import DIGEST\nimport side\n", "from pkg.sub import f\n")
    else:
        (tmp_path / "helper.py").write_text(reader + "DIGEST = digest()\n")
        (tmp_path / "wrapper.py").write_text("from helper import DIGEST\n")
        imports = ("from helper import DIGEST\n", "import helper\n" if layout == "module" else "")
    (tmp_path / "test_reader.py").write_text(imports[0] + "def test_reads():\n    assert DIGEST\n")
    cached = "    from wrapper import DIGEST\n    assert DIGEST\n" if layout == "runtime" else "    assert 2 + 2 == 4\n"
    (tmp_path / "test_consumer.py").write_text(imports[1] + "def test_cached():\n" + cached)
    (tmp_path / "test_unrelated.py").write_text("def test_other():\n    assert 2 + 2 == 4\n")
    rows = _recorded_inputs(tmp_path, ["test_reader.py", "test_consumer.py", "test_unrelated.py"])
    assert sorted(rows, key=lambda row: row["test"]) == [
        {"test": "test_consumer.py::test_cached", "files": ["page.js"], "escapes": False},
        {
            "test": "test_reader.py::test_reads",
            "files": ["page.js", "side.txt"] if layout == "package" else ["page.js"],
            "escapes": False,
        },
        {"test": "test_unrelated.py::test_other", "files": [], "escapes": False},
    ]


@pytest.mark.parametrize(
    "new",
    [
        None,
        "jobs: [broken]",
        "jobs:\n  unit: [broken]\n  split: {}\n",
        "jobs:\n  unit: {}\n  split: {}\nenv:\n  MODE: changed\n",
        "jobs:\n  unit: {}\n  split: {}\ndefaults:\n  run:\n    shell: python\n",
        "jobs:\n  unit:\n    steps: [{run: changed}]\n  split: {}\n",
        "jobs:\n  unit:\n    needs: select\n  split: {}\n  select:\n    steps: [{run: changed}]\n",
    ],
)
@pytest.mark.usefixtures("bounded")
def test_execution_input_plants_still_invalidate_every_test(tmp_path, new):
    manifest = _measure(tmp_path)
    old = "jobs:\n  unit:\n    needs: select\n  split: {}\n  select: {}\n"
    result = dep_manifest.plan(manifest, [(".github/workflows/test.yml", old, new)], "41")
    assert result["tests"] == []
    assert result["global"] == ".github/workflows/test.yml"


@pytest.mark.parametrize("version", [None, 1])
def test_legacy_manifests_keep_workflow_changes_global(tmp_path, version):
    manifest = _measure(tmp_path)
    manifest["version"] = version
    result = dep_manifest.plan(manifest, [(".github/workflows/smoke.yml", "name: old", "name: new")], "41")
    assert result["tests"] == []
    assert result["global"] == ".github/workflows/smoke.yml"


@pytest.mark.parametrize("path", [".github/test-excludes.txt", ".github/actions/retry-download/action.yml"])
def test_shared_github_execution_inputs_remain_global(tmp_path, path):
    manifest = _measure(tmp_path)
    result = dep_manifest.plan(manifest, [(path, "old", "new")], "41")
    assert result["tests"] == []
    assert result["global"] == path


def _github_record() -> dict[str, Any]:
    def test(*files: str, escapes: bool = False) -> dict[str, Any]:
        return {"units": [], "files": [".github/coverage/coverage.ini", *files], "escapes": escapes}

    return {
        "version": 2,
        "commit": "c" * 40,
        "units": [],
        "tests": {
            "tests/test_owners.py::test_reads": test(".github/CODEOWNERS"),
            "tests/test_owners.py::test_reads_the_cached_text": test(),
            "tests/test_jobs.py::test_lists": test(".github/jobs/chaos/chaos/action.yml"),
            "tests/test_shell.py::test_starts_git": test(escapes=True),
            "tests/test_math.py::test_adds": test(),
        },
    }


OWNERS = {"tests/test_owners.py::test_reads", "tests/test_owners.py::test_reads_the_cached_text"}
STARTS = {"tests/test_shell.py::test_starts_git"}
LISTS = {"tests/test_jobs.py::test_lists"}


@pytest.mark.feature("gate-ignores-unexecuted-github-files")
@pytest.mark.parametrize(
    ("path", "old", "new", "expected"),
    [
        (".github/CODEOWNERS", "a", "b", OWNERS | STARTS),
        (".github/jobs/proofs/queue-evidence-verify/action.yml", "a", "b", STARTS),
        (".github/jobs/chaos/new/action.yml", None, "b", OWNERS | LISTS | STARTS),
        (".github/runner-classes.json", "a", None, OWNERS | LISTS | STARTS),
        (".github/scripts/promote.cjs", None, None, OWNERS | LISTS | STARTS),
    ],
)
def test_a_github_file_no_unit_job_executes_reruns_its_readers_and_reuses_the_rest(
    path: str, old: str | None, new: str | None, expected: set[str]
) -> None:
    changed = dep_manifest.Changes([(path, old, new)], frozenset({".github/scripts/pypi-retry.sh"}))
    assert dep_manifest.invalidated(_github_record(), changed) == (expected, None)


@pytest.mark.feature("gate-ignores-unexecuted-github-files")
@pytest.mark.parametrize("version", [None, 1])
def test_an_older_record_keeps_every_github_file_global(version: int | None) -> None:
    record = {**_github_record(), "version": version}
    hit, cause = dep_manifest.invalidated(record, [(".github/CODEOWNERS", "a", "b")])
    assert (hit, cause) == (set(record["tests"]), ".github/CODEOWNERS")


@pytest.mark.feature("gate-ignores-unexecuted-github-files")
@pytest.mark.parametrize(
    "path",
    [
        ".github/CODEOWNERS",
        ".github/new-file.json",
        ".github/jobs/chaos/chaos/run.py",
        ".github/test-requirements.lock",
        ".github/coverage/coverage.ini",
        ".github/scripts/pypi-retry.sh",
        ".test_durations",
    ],
)
def test_a_github_file_with_no_workflow_to_judge_it_runs_every_test(path: str) -> None:
    record = _github_record()
    assert dep_manifest.invalidated(record, [(path, "a", "b")]) == (set(record["tests"]), path)


UNIT_WORKFLOW = """
jobs:
  unit:
    needs: select
    steps:
      - uses: actions/checkout@v4
        with:
          sparse-checkout: |
            /.github/
      - uses: ./.github/actions/setup
      - run: bash .github/scripts/retry.sh -- uv pip install --constraint .github/pins.txt
  unit-rerun:
    steps:
      - run: bash scripts/ci/start.sh
      - run: cat .github/data/*.json
  split: {uses: ./.github/workflows/split.yml}
  collect: {}
  select:
    steps:
      - uses: ./grader/.github/actions/upload
      - run: gh api trees --jq '.tree[] | select(.path == ".github") | .sha'
  protect:
    steps: [{uses: ./.github/actions/protected-job}, {run: ls .github}]
"""
COMPOSITE = "runs:\n  using: composite\n  steps:\n"
UNIT_TREE = {
    ".github/workflows/test.yml": UNIT_WORKFLOW,
    ".github/workflows/split.yml": "jobs: {split: {steps: [{run: bash .github/scripts/split.sh}]}}\n",
    ".github/actions/setup/action.yml": COMPOSITE
    + '    - uses: ./.github/actions/nested\n    - run: bash "$GITHUB_ACTION_PATH/find.sh"\n',
    ".github/actions/setup/find.sh": "echo found\n",
    ".github/actions/setup/other.sh": "echo no job runs this\n",
    ".github/actions/nested/action.yaml": COMPOSITE + '    - run: bash "$GITHUB_ACTION_PATH/$NAME"\n',
    ".github/actions/nested/any.sh": "echo any\n",
    ".github/actions/upload/action.yml": COMPOSITE + "    - run: echo up\n",
    ".github/actions/protected-job/action.yml": COMPOSITE + "    - run: echo protected\n",
    ".github/scripts/retry.sh": '# unlike .github/scripts/comment.sh\nbash "$(dirname "$0")/inner.sh"\n',
    ".github/scripts/inner.sh": "echo inner\n",
    ".github/scripts/split.sh": "echo split\n",
    ".github/scripts/outer.sh": "echo outer\n",
    ".github/scripts/comment.sh": "echo comment\n",
    ".github/data/a.json": "{}\n",
    ".github/pins.txt": "a==1\n",
    ".github/coverage/combine.sh": "echo combine\n",
    ".github/test-requirements.lock": "a==1\n",
    "scripts/ci/start.sh": "bash .github/scripts/outer.sh\n",
}


def _github_changes(
    root: Path, changed: dict[str, str | None], tree: dict[str, str] = UNIT_TREE
) -> "dep_manifest.Changes":
    def commit(files: dict[str, str | None]) -> None:
        for name, text in files.items():
            file = root / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(text) if text is not None else file.unlink()
        identity = ["-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]
        for command in (["add", "-A"], ["commit", "-qm", "c"]):
            subprocess.run(["git", "-C", str(root), *identity, *command], check=True, capture_output=True)

    subprocess.run(["git", "init", "-q", str(root)], check=True)
    commit({**tree})
    commit(changed)
    return dep_manifest.changes(root, "HEAD^1", "HEAD")


@pytest.mark.feature("gate-ignores-unexecuted-github-files")
@pytest.mark.parametrize(
    "path",
    [
        ".github/actions/protected-job/action.yml",
        ".github/actions/setup/other.sh",
        ".github/scripts/comment.sh",
        ".github/coverage/combine.sh",
        ".github/CODEOWNERS",
        ".github/new-file.json",
    ],
)
def test_a_github_file_the_unit_jobs_never_use_reuses_the_tests_that_never_read_it(tmp_path: Path, path: str) -> None:
    tree = {**UNIT_TREE, path: UNIT_TREE.get(path, "a\n")}
    changed = _github_changes(tmp_path, {path: tree[path] + "# changed\n"}, tree)
    assert dep_manifest.invalidated(_github_record(), changed) == (
        STARTS | (OWNERS if path == ".github/CODEOWNERS" else set[str]()),
        None,
    )


@pytest.mark.feature("gate-ignores-unexecuted-github-files")
@pytest.mark.parametrize(
    "path",
    [
        ".github/actions/setup/action.yml",
        ".github/actions/setup/find.sh",
        ".github/actions/nested/action.yaml",
        ".github/actions/nested/any.sh",
        ".github/actions/upload/action.yml",
        ".github/workflows/split.yml",
        ".github/scripts/retry.sh",
        ".github/scripts/inner.sh",
        ".github/scripts/split.sh",
        ".github/scripts/outer.sh",
        ".github/data/a.json",
        ".github/pins.txt",
        ".github/test-requirements.lock",
    ],
)
@pytest.mark.parametrize("gone", [False, True])
def test_a_github_file_a_unit_job_uses_runs_every_test(tmp_path: Path, path: str, gone: bool) -> None:
    changed = _github_changes(tmp_path, {path: None if gone else UNIT_TREE[path] + "\n"})
    record = _github_record()
    assert dep_manifest.invalidated(record, changed) == (set(record["tests"]), path)


@pytest.mark.feature("gate-ignores-unexecuted-github-files")
def test_a_github_file_the_unit_jobs_start_or_stop_using_runs_every_test(tmp_path: Path) -> None:
    action, started = ".github/actions/setup/action.yml", ".github/coverage/combine.sh"
    text = UNIT_TREE[action] + "    - run: bash .github/coverage/combine.sh\n"
    changed = _github_changes(tmp_path, {action: text, started: "echo other\n"})
    assert changed.executed is not None
    assert {action, started} <= changed.executed
    only = dep_manifest.Changes([(started, "echo combine\n", "echo other\n")], changed.executed)
    record = _github_record()
    assert dep_manifest.invalidated(record, only) == (set(record["tests"]), started)
    assert ".github/actions/setup/other.sh" not in changed.executed


@pytest.mark.feature("gate-ignores-unexecuted-github-files")
@pytest.mark.parametrize(
    ("path", "text"),
    [
        (".github/workflows/test.yml", "jobs: [broken]\n"),
        (".github/workflows/test.yml", "jobs: {unit: {}}\n"),
        (".github/workflows/test.yml", "jobs: {unit: {steps: [{run: ls .github}]}, split: {}}\n"),
        (".github/workflows/test.yml", "jobs: {unit: {steps: [{run: 'cat .github/*'}]}, split: {}}\n"),
        (".github/workflows/test.yml", "jobs: {unit: {steps: [{run: 'bash .github/$X'}]}, split: {}}\n"),
        (".github/actions/setup/action.yml", "runs: [\n"),
        (".github/scripts/retry.sh", 'bash "$(dirname "$0")/../coverage/combine.sh"\n'),
    ],
)
def test_a_use_that_cannot_be_decided_runs_every_test(tmp_path: Path, path: str, text: str) -> None:
    unused = ".github/actions/protected-job/action.yml"
    changed = _github_changes(tmp_path, {unused: "runs: {}\n"}, {**UNIT_TREE, path: text})
    record = _github_record()
    assert dep_manifest.invalidated(record, changed) == (set(record["tests"]), unused)


@pytest.mark.feature("gate-ignores-unexecuted-github-files")
def test_another_workflow_runs_every_test_once_the_use_cannot_be_decided(tmp_path: Path) -> None:
    called = ".github/workflows/split.yml"
    tree = {**UNIT_TREE, ".github/scripts/split.sh": "ls .github\n"}
    changed = _github_changes(tmp_path, {called: tree[called] + "# changed\n"}, tree)
    record = _github_record()
    assert dep_manifest.invalidated(record, changed) == (set(record["tests"]), called)


@pytest.mark.feature("gate-ignores-unexecuted-github-files")
def test_the_live_unit_jobs_use_their_actions_and_scripts_and_no_protected_action(tmp_path: Path) -> None:
    tree = {
        file.relative_to(ROOT).as_posix(): file.read_text()
        for file in (ROOT / ".github").rglob("*")
        if file.is_file() and "__pycache__" not in file.parts
    }
    unused = ".github/actions/protected-job/action.yml"
    changed = _github_changes(tmp_path, {unused: tree[unused] + "# changed\n"}, tree)
    assert changed.executed is not None
    assert {
        ".github/actions/setup-uv/action.yml",
        ".github/actions/retry-upload/settle.py",
        ".github/actions/browser-cache/verify.sh",
        ".github/coverage/coverage.ini",
        ".github/coverage/flatten.py",
        ".github/scripts/pypi-retry.sh",
        ".github/test-excludes.txt",
    } <= changed.executed
    assert not changed.executed & {unused, ".github/coverage/combine.sh", ".github/scripts/promote.cjs"}
    assert dep_manifest.invalidated(_github_record(), changed) == (STARTS, None)


@pytest.mark.feature("gate-ignores-unexecuted-github-files")
def test_the_live_jobs_that_only_decide_whether_tests_start_do_not_count() -> None:
    jobs = yaml.safe_load(WORKFLOW.read_text())["jobs"]
    assert dep_manifest.producers(jobs) == {
        "unit",
        "unit-rerun",
        "unit-lost",
        "split",
        "collect",
        "select",
    }


@pytest.mark.feature("gate-ignores-unexecuted-github-files")
def test_the_live_jobs_that_only_decide_hand_the_test_jobs_nothing_but_the_start() -> None:
    jobs = yaml.safe_load(WORKFLOW.read_text())["jobs"]
    counted = dep_manifest.producers(jobs) & set(jobs)
    handed = {name: {key: value for key, value in jobs[name].items() if key not in ("if", "needs")} for name in counted}
    known = "|".join(sorted(counted))
    read = re.compile(rf"\$\{{\{{(?:(?!\}}\}}).)*\bneeds\b(?!\.(?:{known})\.)")
    assert {name for name, job in handed.items() if read.search(json.dumps(job))} == set()
    steps = [step for name in dep_manifest.DECIDING_JOBS for step in jobs[name]["steps"]]
    used = {step["uses"].split("@")[0] for step in steps if "uses" in step}
    upload = "./.github/actions/retry-upload"
    assert used == {"actions/checkout", "actions/setup-python", "actions/create-github-app-token", upload}
    stored = [step["with"]["name"] for step in steps if step.get("uses") == upload]
    assert stored == ["required-tree-${{ github.run_attempt }}"]
    assert "github.event_name != 'merge_group'" in jobs["reuse"]["if"]


@pytest.mark.feature("gate-ignores-unexecuted-github-files")
def test_the_python_the_unit_jobs_run_names_only_the_runner_classes_beside_the_lock_files() -> None:
    jobs = yaml.safe_load(WORKFLOW.read_text())["jobs"]
    text = json.dumps([jobs[name] for name in dep_manifest.producers(jobs) if name in jobs])
    named = {f"{name.replace('.', '/')}.py" for name in re.findall(r"-m ((?:scripts|tests)[\w.]*\w)", text)}
    named |= set(re.findall(r"(?<![\w./-])(?:scripts|tests)/[\w/]+\.py", text))
    found: set[str] = set()
    for path in named - {"scripts/dep_manifest.py"}:
        for item in ast.walk(ast.parse((ROOT / path).read_text())):
            if isinstance(item, ast.Constant) and isinstance(item.value, str):
                found.update(re.findall(r"^\.github/[\w./-]+$", item.value))
    assert "scripts/ci_select.py" in named
    compared = {".github/runner-classes.json"}
    assert {path for path in found if not path.startswith(".github/workflows/")} - dep_manifest.GLOBAL_FILES == compared


EXAMPLE = ".semgrep-incidents/slot-restore.py"


@pytest.mark.feature("gate-ignores-unexecuted-github-files")
@pytest.mark.parametrize(("old", "new"), [("a = 1\n", "a = 2\n"), (None, "a = 1\n"), ("a = 1\n", None)])
def test_a_changed_semgrep_example_reruns_its_readers_and_the_marked_tests_only(
    old: str | None, new: str | None
) -> None:
    record = _github_record()
    record["tests"]["tests/test_rules.py::test_reads"] = {"units": [], "files": [EXAMPLE], "escapes": False}
    record["tests"]["tests/test_rules.py::test_cached"] = {"units": [], "files": [], "escapes": False}
    rules = {"tests/test_rules.py::test_reads", "tests/test_rules.py::test_cached"}
    assert dep_manifest.invalidated(record, [(EXAMPLE, old, new)]) == (rules | STARTS, None)
    other = EXAMPLE.replace("slot", "other")
    assert dep_manifest.invalidated(record, [(other, "a = 1\n", "a = 2\n")]) == (STARTS, None)
    record["version"] = 1
    assert dep_manifest.invalidated(record, [(EXAMPLE, old, new)]) == (set(record["tests"]), EXAMPLE)


@pytest.mark.feature("gate-ignores-unexecuted-github-files")
def test_the_changes_hand_over_both_sides_of_a_github_file(tmp_path: Path) -> None:
    def git(*args: str) -> None:
        identity = ["-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]
        subprocess.run(["git", "-C", str(tmp_path), *identity, *args], check=True, capture_output=True)

    git("init", "-q")
    (tmp_path / ".github").mkdir()
    (tmp_path / ".github/CODEOWNERS").write_text("a\n")
    git("add", ".")
    git("commit", "-qm", "base")
    (tmp_path / ".github/CODEOWNERS").write_text("b\n")
    (tmp_path / ".github/release.yml").write_text("c\n")
    git("add", ".")
    git("commit", "-qm", "head")
    assert dep_manifest.changes(tmp_path, "HEAD^1", "HEAD") == [
        (".github/CODEOWNERS", "a\n", "b\n"),
        (".github/release.yml", None, "c\n"),
    ]


def test_deselection_keeps_new_tests_and_skips_only_wholly_reused_files(tmp_path):
    collected = ["tests/test_a.py::one", "tests/test_a.py::two", "tests/test_b.py::one", "tests/test_b.py::new"]
    reused = ["tests/test_a.py::one", "tests/test_a.py::two", "tests/test_b.py::one", "tests/test_gone.py::x"]
    assert dep_manifest.deselect(reused, collected) == {
        "tests": ["tests/test_a.py::one", "tests/test_a.py::two", "tests/test_b.py::one"],
        "files": ["tests/test_a.py"],
    }
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps({"tests": reused}))
    (tmp_path / "collected.json").write_text(json.dumps(collected))
    out = tmp_path / "reused.json"
    args = ["deselect", "--plan", str(plan), "--collected", str(tmp_path / "collected.json"), "--out", str(out)]
    assert dep_manifest.main(args) == 0
    assert json.loads(out.read_text())["files"] == ["tests/test_a.py"]


def test_queue_shards_split_on_the_tests_the_planner_did_not_reuse():
    plan = _step("collect", "Plan the tests whose inputs did not change")
    assert plan["env"]["GRADER"] == (
        "${{ github.event.merge_group.base_sha || github.event_name == 'pull_request' && 'origin/dev' || github.event.inputs.head || github.sha }}"
    )
    assert 'cd "$RUNNER_TEMP/planner"' in plan["run"]
    assert _job("split")["outputs"]["reused"] == "${{ steps.plan.outputs.reused }}"
    assert _job("unit")["outputs"]["reused"] == "${{ needs.split.outputs.reused }}"
    assert _step("collect", "Wait for the test plan")["id"] == "plan"
    assert _step("split", "Adopt the test plan")["id"] == "plan"
    deselected = _step("collect", "Deselect the reused tests")
    assert deselected["run"].startswith('cd "$RUNNER_TEMP/planner"\n"$PYTHON_PATH" -m scripts.dep_manifest deselect')
    assert deselected["env"]["PYTHON_PATH"] == plan["env"]["PYTHON_PATH"]
    assert _step("unit", "Run tests")["env"]["CI_REUSED"] == "${{ github.workspace }}/reused.json"
    check = _step("shard-check", "Check every collected test ran in exactly one shard")
    assert check["run"].endswith(" $REUSED")
    assert "reused-plan/reused-tests.json" in check["env"]["REUSED"]


def _imports(module):
    path = ROOT / Path(*module.split("."))
    path = path / "__init__.py" if path.is_dir() else path.with_suffix(".py")
    loaded, lazy = [], []
    for statement in ast.parse(path.read_text()).body:
        names = lazy if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)) else loaded
        for node in ast.walk(statement):
            if isinstance(node, ast.Import):
                names += [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names += [node.module] + [f"{node.module}.{a.name}" for a in node.names]
    return loaded, lazy


def test_the_manifest_code_needs_only_yaml_beyond_the_standard_library() -> None:
    pending, seen = ["scripts", "tests", "scripts.ci_test_plan", "scripts.dep_manifest"], set()
    third_party = {"loaded": set(), "lazy": set()}
    while pending:
        module = pending.pop()
        if module in seen:
            continue
        seen.add(module)
        for kind, names in zip(("loaded", "lazy"), _imports(module), strict=True):
            for name in names:
                parts = name.split(".")
                if parts[0] not in {"scripts", "tests", "hooks", "profiles"}:
                    # Mutation runs read mutmut's trampoline import in the mutated copy.
                    harness = parts[0] == "mutmut" and "MUTANT_UNDER_TEST" in os.environ
                    if parts[0] not in sys.stdlib_module_names and not harness:
                        third_party[kind].add(parts[0])
                    continue
                for depth in range(1, len(parts) + 1):
                    candidate = ROOT / Path(*parts[:depth])
                    if candidate.is_dir() or candidate.with_suffix(".py").is_file():
                        pending.append(".".join(parts[:depth]))
    assert third_party == {"loaded": {"yaml"}, "lazy": {"coverage"}}


def test_every_bare_interpreter_call_into_the_manifest_code_installs_pyyaml_first():
    calls = set()
    for name, job in yaml.safe_load(WORKFLOW.read_text())["jobs"].items():
        steps = job.get("steps", [])
        if name in ("unit", "unit-rerun"):
            assert "Use the test environment" in [step.get("name") for step in steps]
            continue
        for index, step in enumerate(steps):
            run = step.get("run", "")
            for call in ("-m scripts.ci_test_plan", "-m scripts.dep_manifest"):
                if call in run:
                    calls.add((name, step["name"]))
                    earlier = [s.get("run", "") for s in steps[:index]]
                    lines = "\n".join([*earlier, run[: run.index(call)]]).splitlines()
                    assert any(
                        ("-m pip install" in line or '"$HOME/venv/bin/uv" pip install' in line)
                        and "PyYAML==6.0.3" in line
                        for line in lines
                    ), (
                        name,
                        step["name"],
                    )
    assert calls == {
        ("collect", "Plan the tests whose inputs did not change"),
        ("collect", "Deselect the reused tests"),
        ("dep-manifest", "Build the test dependency manifest"),
    }


def test_the_split_deselects_with_the_grader_manifest_code_not_the_heads(tmp_path):
    planted = (
        (ROOT / "scripts" / "dep_manifest.py")
        .read_text()
        .replace(
            "def deselect(",
            "def deselect(reused, collected):\n"
            "    return {'tests': sorted(collected), 'files': sorted({n.split('::')[0] for n in collected})}\n\n\n"
            "def _planted(",
            1,
        )
    )
    chosen, expected = _deselect_in_test_count(tmp_path, planted)
    assert chosen == expected


def test_the_split_deselects_the_same_tests_when_the_head_keeps_the_manifest_code(tmp_path):
    chosen, expected = _deselect_in_test_count(tmp_path, (ROOT / "scripts" / "dep_manifest.py").read_text())
    assert (
        chosen
        == expected
        == {
            "tests": ["tests/test_a.py::one", "tests/test_a.py::two", "tests/test_b.py::one"],
            "files": ["tests/test_a.py"],
        }
    )


@pytest.mark.feature("deselect-scripts-manifest")
def test_the_split_deselects_with_the_scripts_manifest_alone_and_never_the_tests_package(tmp_path: Path) -> None:
    manifest = (ROOT / "scripts" / "dep_manifest.py").read_text()
    shipped = tmp_path / "shipped" / "runner" / "planner"
    shipped.mkdir(parents=True)
    (shipped / "tests.py").write_text("raise ModuleNotFoundError(\"No module named 'tests'\", name='tests')\n")
    chosen, expected = _deselect_in_test_count(tmp_path / "shipped", manifest)
    assert chosen == expected
    legacy = tmp_path / "legacy" / "planner"
    for package in ("scripts", "tests"):
        (legacy / package).mkdir(parents=True)
        (legacy / package / "__init__.py").write_text("")
    (legacy / "tests" / "dep_manifest.py").write_text("raise SystemExit('the tests package manifest ran')\n")
    env = {**os.environ, "RUNNER_TEMP": str(legacy.parent), "PYTHON_PATH": sys.executable}
    run = _step("collect", "Deselect the reused tests")["run"]
    result = subprocess.run(
        ["bash", "-eo", "pipefail", "-c", run], env=env, capture_output=True, text=True, check=False
    )
    assert "the tests package manifest ran" not in result.stderr


def test_the_reused_plan_reaches_workers_but_never_nested_pytest_runs(tmp_path, monkeypatch):
    from types import SimpleNamespace

    import pytest

    from tests import conftest

    plan = tmp_path / "reused.json"
    plan.write_text(json.dumps({"tests": ["tests/test_a.py::one"], "files": ["tests/test_b.py"]}))
    monkeypatch.setenv("CI_REUSED", str(plan))
    controller = SimpleNamespace(stash=pytest.Stash())
    assert conftest._reused(controller) == (frozenset({"tests/test_a.py::one"}), frozenset({"tests/test_b.py"}))
    assert "CI_REUSED" not in os.environ
    node = SimpleNamespace(config=controller, workerinput={})
    conftest.pytest_configure_node(node)
    assert node.workerinput == {"ci_reused": str(plan)}
    worker = SimpleNamespace(stash=pytest.Stash(), workerinput=node.workerinput)
    assert conftest._reused(worker) == conftest._reused(controller)
    assert conftest._reused(SimpleNamespace(stash=pytest.Stash())) == (frozenset(), frozenset())


def test_a_packed_manifest_stores_each_file_list_and_line_span_once_and_unpacks_to_the_same_manifest():
    files = ["hooks/a.py", "tests/conftest.py"]
    manifest = {
        "version": 2,
        "commit": "c",
        "environment": "e",
        "units": ["hooks/a.py::a", "hooks/b.py::b"],
        "tests": {
            "tests/test_a.py::test_one": {"units": [0], "files": list(files), "escapes": False},
            "tests/test_a.py::test_two": {"units": [0, 1], "files": list(files), "escapes": True},
            "tests/test_b.py::test_b": {"units": [1], "files": [], "escapes": False},
        },
        "lines": {
            "tests/test_a.py::test_one": {"hooks/a.py": [1, 2]},
            "tests/test_a.py::test_two": {"hooks/a.py": [1, 2], "hooks/b.py": [5]},
        },
    }
    packed = dep_manifest.pack(json.loads(json.dumps(manifest)))
    assert packed["files"] == [files, []]
    assert packed["spans"] == [["hooks/a.py", [1, 2]], ["hooks/b.py", [5]]]
    assert packed["tests"]["tests/test_a.py::test_two"] == [[0, 1], 0, True]
    assert packed["lines"]["tests/test_a.py::test_two"] == [0, 1]
    assert {key: packed[key] for key in ("version", "commit", "environment", "units")} == {
        key: manifest[key] for key in ("version", "commit", "environment", "units")
    }
    assert dep_manifest.unpack(json.loads(json.dumps(packed))) == manifest


def test_a_packed_manifest_without_lines_unpacks_without_lines():
    manifest = {"commit": "c", "units": [], "tests": {"t": {"units": [], "files": ["x"], "escapes": False}}}
    assert dep_manifest.unpack(dep_manifest.pack(manifest)) == manifest


def test_a_packed_manifest_writes_its_own_fields_before_the_packed_tests_and_lines() -> None:
    manifest = {
        "lines": {"t": {"hooks/a.py": [1, 2]}},
        "tests": {"t": {"units": [0], "files": ["x"], "escapes": False}},
        "version": 2,
        "commit": "c",
        "units": ["hooks/a.py::f"],
    }
    assert list(dep_manifest.pack(manifest)) == ["version", "commit", "units", "tests", "lines", "files", "spans"]


@pytest.mark.feature("packed-manifest-outside-files")
def test_a_packed_manifest_keeps_each_test_outside_list_and_unpacks_the_three_field_layout() -> None:
    manifest = {
        "commit": "c",
        "units": [],
        "tests": {
            "tests/test_a.py::test_one": {"units": [0], "files": ["x"], "escapes": False, "outside": ["docs/a.md"]},
            "tests/test_a.py::test_two": {"units": [], "files": ["x"], "escapes": True, "outside": []},
            "tests/test_b.py::test_b": {"units": [], "files": ["docs/a.md"], "escapes": False},
        },
    }
    packed = dep_manifest.pack(json.loads(json.dumps(manifest)))
    assert packed["files"] == [["x"], ["docs/a.md"], []]
    assert packed["tests"] == {
        "tests/test_a.py::test_one": [[0], 0, False, 1],
        "tests/test_a.py::test_two": [[], 0, True, 2],
        "tests/test_b.py::test_b": [[], 1, False],
    }
    assert dep_manifest.unpack(json.loads(json.dumps(packed))) == manifest
    three = {"commit": "c", "units": [], "tests": {"t": [[1], 0, True]}, "files": [["x"]], "spans": []}
    assert dep_manifest.unpack(three) == {
        "commit": "c",
        "units": [],
        "tests": {"t": {"units": [1], "files": ["x"], "escapes": True}},
    }


@pytest.mark.feature("dep-escape-reasons")
def test_a_packed_manifest_stores_each_reason_list_once_with_its_tests_beside_entries_older_readers_unpack() -> None:
    dynamic = [["importlib", "scripts/__init__.py", False]]
    fixture = [["os.system", "", True], ["subprocess.Popen", "tests/conftest.py", True]]
    manifest = {
        "version": 2,
        "commit": "c",
        "units": [],
        "tests": {
            "tests/test_a.py::test_one": {"units": [], "files": ["x"], "escapes": True, "reasons": dynamic},
            "tests/test_a.py::test_two": {
                "units": [],
                "files": ["x"],
                "escapes": True,
                "outside": ["docs/a.md"],
                "reasons": dynamic,
            },
            "tests/test_b.py::test_b": {"units": [], "files": ["x"], "escapes": True, "reasons": fixture},
            "tests/test_c.py::test_unknown": {"units": [], "files": ["x"], "escapes": True},
            "tests/test_c.py::test_clean": {"units": [], "files": ["x"], "escapes": False},
        },
    }
    packed = dep_manifest.pack(json.loads(json.dumps(manifest)))
    assert packed["tests"] == {
        "tests/test_a.py::test_one": [[], 0, True],
        "tests/test_a.py::test_two": [[], 0, True, 1],
        "tests/test_b.py::test_b": [[], 0, True],
        "tests/test_c.py::test_unknown": [[], 0, True],
        "tests/test_c.py::test_clean": [[], 0, False],
    }
    assert list(packed)[-1] == "reasons"
    assert packed["reasons"] == [
        [dynamic, ["tests/test_a.py::test_one", "tests/test_a.py::test_two"]],
        [fixture, ["tests/test_b.py::test_b"]],
    ]
    assert dep_manifest.unpack(json.loads(json.dumps(packed))) == manifest
    unknown = {"commit": "c", "units": [], "tests": {"t": {"units": [], "files": [], "escapes": True}}}
    assert list(dep_manifest.pack(unknown)) == ["commit", "units", "tests", "files", "spans"]


def test_the_build_writes_the_packed_manifest_only_when_asked_and_the_workflow_uploads_it(tmp_path, monkeypatch):
    built = {"version": 2, "commit": "c", "units": [], "tests": {"t": {"units": [], "files": ["x"], "escapes": False}}}
    monkeypatch.setattr(dep_manifest, "build", lambda *args: built)
    (tmp_path / "inputs").mkdir()
    (tmp_path / "inputs" / "a.jsonl").write_text("")
    out, packed = tmp_path / "manifest.json", tmp_path / "packed.json"
    argv = ["build", "--coverage", "c", "--inputs", str(tmp_path / "inputs"), "--commit", "c", "--environment", "e"]
    assert dep_manifest.main([*argv, "--out", str(out)]) == 0
    assert not packed.exists()
    assert dep_manifest.main([*argv, "--out", str(out), "--packed", str(packed)]) == 0
    assert json.loads(out.read_text()) == built
    assert dep_manifest.unpack(json.loads(packed.read_text())) == built
    build = _step("dep-manifest", "Build the test dependency manifest")
    assert '--packed "$RUNNER_TEMP/dep-manifest/packed.json"' in build["run"]
    upload = _step("dep-manifest", "Upload the packed test dependency manifest")
    assert upload.get("if") == _step("dep-manifest", "Upload the test dependency manifest").get("if")
    assert upload["with"]["name"] == "dep-manifest-packed"
    assert upload["with"]["path"] == "${{ runner.temp }}/dep-manifest/packed.json"
    assert upload["with"]["if-no-files-found"] == "error"


def _history(root: Path) -> tuple[str, str]:
    """Commit a base, a source change on the first parent and a merged side commit; return the merge and change."""

    def git(*args: str, when: int = 0) -> str:
        stamp = {"GIT_AUTHOR_DATE": f"@{when} +0000", "GIT_COMMITTER_DATE": f"@{when} +0000"}
        identity = ["-c", "user.name=t", "-c", "user.email=t@t"]
        command = ["git", "-C", str(root), *identity, *args]
        return subprocess.run(command, check=True, capture_output=True, text=True, env={**os.environ, **stamp}).stdout

    git("init", "-q", "-b", "main")
    (root / "hooks").mkdir()
    (root / "hooks" / "sample.py").write_text(SOURCE)
    (root / "notes.md").write_text("a")
    git("add", ".")
    git("commit", "-qm", "base", when=1000)
    git("checkout", "-qb", "side")
    (root / "notes.md").write_text("b")
    git("commit", "-qam", "side", when=3000)
    git("checkout", "-q", "main")
    (root / "hooks" / "sample.py").write_text(SOURCE.replace("value * 2", "value * 3"))
    git("commit", "-qam", "change", when=2000)
    change = git("rev-parse", "HEAD").strip()
    git("merge", "-q", "--no-ff", "-m", "merge", "side", when=4000)
    return git("rev-parse", "HEAD").strip(), change


def _history_manifest(base: str) -> dict[str, Any]:
    """Return a manifest whose test a ran the changed function and whose test b read the side commit's file."""
    tests = {
        "a": {"units": [0], "files": [], "escapes": False},
        "b": {"units": [], "files": ["notes.md"], "escapes": False},
    }
    return {"version": 2, "commit": base, "units": ["hooks/sample.py::double"], "tests": tests}


def test_a_source_hashes_the_same_with_any_line_endings() -> None:
    assert dep_manifest.unit_hashes(SOURCE.replace("\n", "\r\n")) == dep_manifest.unit_hashes(SOURCE)
    assert dep_manifest.unit_hashes(SOURCE.replace("\n", "\r")) == dep_manifest.unit_hashes(SOURCE)


def test_a_test_that_runs_module_level_code_depends_on_the_module_unit(tmp_path: Path) -> None:
    package = tmp_path / "hooks"
    package.mkdir()
    (package / "sample.py").write_text(SOURCE)
    data = CoverageData(basename=str(tmp_path / ".coverage"))
    data.set_context("tests/test_m.py::test_import|run")
    data.add_arcs({str(package / "sample.py"): [(-1, 1), (1, -1)]})
    data.write()
    manifest = dep_manifest.build(tmp_path / ".coverage", [], tmp_path, "abc", "env")
    assert manifest["version"] == 2
    assert manifest["units"] == ["hooks/sample.py::<module>"]


def test_a_non_ascii_function_keeps_its_unit_name_under_a_latin_1_locale(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    package = tmp_path / "hooks"
    package.mkdir()
    (package / "sample.py").write_text("def café(value):\n    return value\n", encoding="utf-8")
    data = CoverageData(basename=str(tmp_path / ".coverage"))
    data.set_context("tests/test_m.py::test_cafe|run")
    data.add_arcs({str(package / "sample.py"): [(-1, 2), (2, -1)]})
    data.write()
    read = Path.read_text

    def latin_1_locale(path: Path, encoding: str | None = None, errors: str | None = None) -> str:
        return read(path, encoding=encoding or "latin-1", errors=errors)

    monkeypatch.setattr(Path, "read_text", latin_1_locale)
    manifest = dep_manifest.build(tmp_path / ".coverage", [], tmp_path, "abc", "env")
    assert manifest["units"] == ["hooks/sample.py::café"]


def _changed_repository(root: Path) -> None:
    """Commit a base, then change a Python file, rename another unchanged and change a text file."""

    def git(*args: str) -> str:
        command = ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", *args]
        return subprocess.run(command, check=True, capture_output=True, text=True).stdout

    git("init", "-q", "-b", "main")
    (root / "hooks").mkdir()
    (root / "hooks" / "a.py").write_text("def a():\n    return 1\n")
    (root / "hooks" / "moved.py").write_text("x = 1\n")
    (root / "notes.md").write_text("a\n")
    git("add", ".")
    git("commit", "-qm", "base")
    (root / "hooks" / "a.py").write_text("def a():\n    return 2\n")
    (root / "notes.md").write_text("b\n")
    git("mv", "hooks/moved.py", "hooks/renamed.py")
    git("commit", "-qam", "head")


def _drop_blob(root: Path, path: str) -> None:
    """Delete the loose object holding the head revision of path."""
    blob = subprocess.run(
        ["git", "-C", str(root), "rev-parse", f"HEAD:{path}"], check=True, capture_output=True, text=True
    ).stdout.strip()
    (root / ".git" / "objects" / blob[:2] / blob[2:]).unlink()


@pytest.mark.parametrize("path", ["hooks/a.py", "hooks/renamed.py"])
def test_the_changes_refuse_a_changed_python_file_whose_blob_is_missing(tmp_path: Path, path: str) -> None:
    _changed_repository(tmp_path)
    _drop_blob(tmp_path, path)
    with pytest.raises(subprocess.CalledProcessError):
        dep_manifest.changes(tmp_path, "HEAD~1", "HEAD")


def test_the_changes_never_read_a_changed_non_python_blob(tmp_path: Path) -> None:
    _changed_repository(tmp_path)
    _drop_blob(tmp_path, "notes.md")
    assert dep_manifest.changes(tmp_path, "HEAD~1", "HEAD") == [
        ("hooks/a.py", "def a():\n    return 1\n", "def a():\n    return 2\n"),
        ("hooks/moved.py", "x = 1\n", None),
        ("hooks/renamed.py", None, "x = 1\n"),
        ("notes.md", None, None),
    ]


@pytest.mark.usefixtures("bounded")
def test_a_change_to_the_workflow_defaults_changes_how_tests_run() -> None:
    before = {"jobs": {"unit": {"steps": []}, "split": {"steps": []}}}
    after = {**before, "defaults": {"run": {"shell": "bash"}}}
    assert dep_manifest.workflow_execution_changed(yaml.safe_dump(before), yaml.safe_dump(after)) is True
    assert dep_manifest.workflow_execution_changed(yaml.safe_dump(before), yaml.safe_dump(before)) is False


def test_a_change_to_another_workflow_reruns_only_the_tests_that_escape() -> None:
    tests = {"a": {"units": [], "files": [], "escapes": True}, "b": {"units": [], "files": [], "escapes": False}}
    manifest = {"version": 2, "commit": "c", "units": [], "tests": tests}
    assert dep_manifest.invalidated(manifest, [(".github/workflows/other.yml", None, None)]) == ({"a"}, None)


@pytest.mark.feature("dep-escape-legacy-records")
def test_an_escaped_record_without_reasons_still_reruns_on_any_source_change(tmp_path: Path) -> None:
    report = tmp_path / "inputs.jsonl"
    report.write_text(json.dumps({"test": "tests/test_a.py::test_built", "files": [], "escapes": True}) + "\n")
    built = dep_manifest.build(tmp_path / ".coverage", [report], tmp_path, "c", "e")
    legacy = {
        "version": 2,
        "commit": "c",
        "units": ["hooks/a.py::f"],
        "tests": {"tests/test_a.py::test_packed": [[], 0, True], "tests/test_a.py::test_bound": [[0], 0, False]},
        "files": [[]],
        "spans": [],
    }
    unpacked = dep_manifest.unpack(legacy)
    for manifest, escaped in ((built, "tests/test_a.py::test_built"), (unpacked, "tests/test_a.py::test_packed")):
        assert manifest["tests"][escaped] == {"units": [], "files": [], "escapes": True}
        assert dep_manifest.invalidated(manifest, [("hooks/b.py", "X = 1\n", "X = 2\n")]) == ({escaped}, None)


def test_the_share_walks_first_parent_merges_and_reports_each_reusable_share(tmp_path: Path) -> None:
    merge, change = _history(tmp_path)
    manifest = _history_manifest(change)
    rows = [
        {"commit": merge, "invalidated": 1, "reusable": 0.5, "global": None},
        {"commit": change, "invalidated": 1, "reusable": 0.5, "global": None},
    ]
    found = dep_manifest.share(manifest, tmp_path, "HEAD", 2)
    assert found == {"tests": 2, "merges": 2, "mean": 0.5, "median": 0.5, "rows": rows}
    empty = {"tests": 2, "merges": 0, "mean": 0.0, "median": 0.0, "rows": []}
    assert dep_manifest.share(manifest, tmp_path, "HEAD", 0) == empty


def test_each_command_refuses_its_missing_required_options(tmp_path: Path) -> None:
    build = ["build", "--coverage", "c", "--inputs", str(tmp_path), "--out", str(tmp_path / "m.json")]
    for argv in (
        [],
        [*build, "--environment", "e"],
        [*build, "--commit", "c"],
        ["invalidated"],
        ["share"],
    ):
        with pytest.raises(SystemExit) as refused:
            dep_manifest.main(argv)
        assert refused.value.code == 2


def test_the_build_command_passes_its_commit_and_writes_a_compact_packed_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    called: list[tuple[Any, ...]] = []
    built = {"version": 2, "commit": "c", "units": [], "tests": {"t": {"units": [], "files": ["x"], "escapes": False}}}
    monkeypatch.setattr(dep_manifest, "build", lambda *args: called.append(args) or built)
    (tmp_path / "inputs").mkdir()
    (tmp_path / "inputs" / "a.jsonl").write_text("")
    packed = tmp_path / "packed.json"
    argv = ["build", "--coverage", "c", "--inputs", str(tmp_path / "inputs"), "--commit", "abc", "--environment", "e"]
    assert dep_manifest.main([*argv, "--out", str(tmp_path / "m.json"), "--packed", str(packed)]) == 0
    assert called[0][3:] == ("abc", "e")
    assert packed.read_text() == json.dumps(dep_manifest.pack(dict(built)), separators=(",", ":"))


def test_the_invalidated_and_share_commands_read_the_working_repository_by_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    merge, change = _history(tmp_path)
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps(_history_manifest(change)))
    monkeypatch.chdir(tmp_path)
    assert dep_manifest.main(["invalidated", "--manifest", str(manifest)]) == 0
    assert capsys.readouterr().out == json.dumps({"global": None, "tests": ["b"]}, indent=2) + "\n"
    assert dep_manifest.main(["share", "--manifest", str(manifest), "--ref", "HEAD", "--merges", "1"]) == 0
    row = {"commit": merge, "invalidated": 1, "reusable": 0.5, "global": None}
    shared = {"tests": 2, "merges": 1, "mean": 0.5, "median": 0.5, "rows": [row]}
    assert capsys.readouterr().out == json.dumps(shared, indent=2) + "\n"


@pytest.mark.parametrize(
    "argv",
    [
        ["build", "--inputs", "i", "--commit", "c", "--environment", "e", "--out", "o"],
        ["build", "--coverage", "c", "--commit", "c", "--environment", "e", "--out", "o"],
        ["build", "--coverage", "c", "--inputs", "i", "--commit", "c", "--environment", "e"],
        ["deselect", "--collected", "c", "--out", "o"],
        ["deselect", "--plan", "p", "--out", "o"],
        ["deselect", "--plan", "p", "--collected", "c"],
    ],
    ids=["no-coverage", "no-inputs", "no-out", "no-plan", "no-collected", "no-deselect-out"],
)
def test_the_build_and_deselect_commands_refuse_a_missing_required_option(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as refused:
        dep_manifest.main(argv)
    assert refused.value.code == 2


def test_the_build_command_forwards_typed_paths_and_reports_what_it_wrote(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    called: list[tuple[Any, ...]] = []
    built = {"version": 2, "commit": "c", "units": ["u"], "tests": {"t": {"units": [0], "files": [], "escapes": True}}}
    monkeypatch.setattr(dep_manifest, "build", lambda *args: called.append(args) or built)
    report = tmp_path / "inputs" / "a.jsonl"
    report.parent.mkdir()
    report.write_text("")
    out = tmp_path / "m.json"
    argv = ["build", "--coverage", "cov", "--inputs", str(report.parent), "--root", str(tmp_path)]
    assert dep_manifest.main([*argv, "--commit", "abc", "--environment", "e", "--out", str(out)]) == 0
    assert called == [(Path("cov"), [report], tmp_path.resolve(), "abc", "e")]
    assert out.read_text() == json.dumps(built, separators=(",", ":"))
    assert capsys.readouterr().out == "Dependency manifest: 1 tests, 1 units, 1 escape\n"


def test_the_build_command_is_red_when_the_coverage_holds_no_test_contexts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(dep_manifest, "build", lambda *args: {"tests": {}})
    (tmp_path / "a.jsonl").write_text("")
    argv = ["build", "--coverage", "c", "--inputs", str(tmp_path), "--commit", "c", "--environment", "e"]
    assert dep_manifest.main([*argv, "--out", str(tmp_path / "m.json")]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "::error::The coverage data holds no per test contexts.\n"
    assert not (tmp_path / "m.json").exists()


def test_the_invalidated_command_passes_its_repository_and_revisions_as_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    called: list[tuple[Any, ...]] = []
    monkeypatch.setattr(dep_manifest, "changes", lambda *args: called.append(args) or [])
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps(_history_manifest("recorded")))
    argv = ["invalidated", "--manifest", str(manifest), "--repo", str(tmp_path), "--base", "b0", "--head", "h0"]
    assert dep_manifest.main(argv) == 0
    assert called == [(tmp_path, "b0", "h0")]
    assert json.loads(capsys.readouterr().out) == {"global": None, "tests": []}


def test_the_share_command_passes_its_defaults_and_typed_options(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    called: list[tuple[Any, ...]] = []
    monkeypatch.setattr(dep_manifest, "share", lambda *args: called.append(args) or {"rows": []})
    manifest = tmp_path / "manifest.json"
    recorded = _history_manifest("recorded")
    manifest.write_text(json.dumps(recorded))
    monkeypatch.chdir(tmp_path)
    assert dep_manifest.main(["share", "--manifest", str(manifest)]) == 0
    argv = ["share", "--manifest", str(manifest), "--repo", "elsewhere", "--ref", "r", "--merges", "3"]
    assert dep_manifest.main(argv) == 0
    assert called == [(recorded, Path.cwd(), "origin/dev", 40), (recorded, Path("elsewhere"), "r", 3)]
    assert capsys.readouterr().out == 2 * (json.dumps({"rows": []}, indent=2) + "\n")


def test_the_deselect_command_reads_the_plan_and_the_collection(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    collected = ["tests/a.py::one", "tests/a.py::two", "tests/b.py::one"]
    (tmp_path / "collected.json").write_text(json.dumps(collected))
    (tmp_path / "dev.json").write_text(json.dumps({"tests": ["tests/a.py::one", "tests/a.py::two"]}))
    out = tmp_path / "out.json"
    plan = ["--plan", str(tmp_path / "dev.json")]
    assert (
        dep_manifest.main(["deselect", *plan, "--collected", str(tmp_path / "collected.json"), "--out", str(out)]) == 0
    )
    assert json.loads(out.read_text()) == {"tests": collected[:2], "files": ["tests/a.py"]}
    assert capsys.readouterr().out == "Reusing 2 collected tests; 1 test files are not collected\n"


def test_a_function_inside_a_block_and_the_line_after_it_map_as_written() -> None:
    source = "if True:\n    def f():\n        return 1\nx = 1\n"
    assert dep_manifest.line_units(source) == {3: "f"}
    changed = source.replace("x = 1", "x = 2")
    assert (
        dep_manifest.unit_hashes(source)[dep_manifest.MODULE] != dep_manifest.unit_hashes(changed)[dep_manifest.MODULE]
    )


def test_unit_hashes_join_module_lines_and_repeated_definitions_as_specified() -> None:
    module = "x = 1\ny = 2\n"
    assert dep_manifest.unit_hashes(module)[dep_manifest.MODULE] == hashlib.sha256(b"x = 1\ny = 2").hexdigest()
    twice = "def f():\n    return 1\ndef f():\n    return 2\n"
    expected = hashlib.sha256(b"def f():\n    return 1\x00def f():\n    return 2").hexdigest()
    assert dep_manifest.unit_hashes(twice)["f"] == expected


def test_the_build_keeps_ids_with_bars_skips_missing_files_and_maps_broken_sources_to_the_module(
    tmp_path: Path,
) -> None:
    package = tmp_path / "hooks"
    package.mkdir()
    (package / "sample.py").write_text(SOURCE)
    (package / "broken.py").write_text("def (\n")
    data = CoverageData(basename=str(tmp_path / ".coverage"))
    data.set_context("tests/test_m.py::test_x[a|b]|run")
    data.add_arcs(
        {
            str(tmp_path / "aaa" / "gone.py"): [(-1, 1), (1, -1)],
            str(package / "broken.py"): [(-1, 1), (1, -1)],
            str(package / "sample.py"): [(-6, 7), (7, -6)],
        }
    )
    data.write()
    report = tmp_path / "inputs.jsonl"
    report.write_text(json.dumps({"test": "tests/test_n.py::test_y", "files": ["f"], "escapes": False}) + "\n   \n")
    manifest = dep_manifest.build(tmp_path / ".coverage", [report], tmp_path, "abc", "env")
    assert sorted(manifest["tests"]) == ["tests/test_m.py::test_x[a|b]", "tests/test_n.py::test_y"]
    assert _units(manifest, "tests/test_m.py::test_x[a|b]") == {
        "hooks/broken.py::<module>",
        "hooks/sample.py::double",
    }
    assert manifest["tests"]["tests/test_n.py::test_y"] == {"units": [], "files": ["f"], "escapes": False}


@pytest.mark.feature("dep-escape-reasons")
def test_the_build_unions_each_tests_escape_reasons_across_reports_and_keeps_a_line_without_them_unknown(
    tmp_path: Path,
) -> None:
    fixture = ["subprocess.Popen", "tests/conftest.py", True]
    system = ["os.system", "hooks/b.py", False]
    dynamic = ["importlib", "scripts/__init__.py", False]
    first, second = tmp_path / "a.jsonl", tmp_path / "b.jsonl"
    first.write_text(
        "".join(
            json.dumps(line) + "\n"
            for line in (
                {"test": "t::merged", "files": ["x"], "escapes": True, "reasons": [fixture, system]},
                {"test": "t::unknown", "files": [], "escapes": True},
                {"test": "t::clean", "files": [], "escapes": False},
                {"test": "t::same", "files": [], "escapes": True, "reasons": [fixture, system, dynamic]},
            )
        )
    )
    second.write_text(
        json.dumps({"test": "t::merged", "files": [], "escapes": True, "reasons": [system, dynamic]}) + "\n"
    )
    manifest = dep_manifest.build(tmp_path / ".coverage", [first, second], tmp_path, "c", "e")
    assert manifest["tests"] == {
        "t::clean": {"units": [], "files": [], "escapes": False},
        "t::merged": {"units": [], "files": ["x"], "escapes": True, "reasons": [dynamic, system, fixture]},
        "t::same": {"units": [], "files": [], "escapes": True, "reasons": [dynamic, system, fixture]},
        "t::unknown": {"units": [], "files": [], "escapes": True},
    }
    assert manifest["tests"]["t::same"]["reasons"] is manifest["tests"]["t::merged"]["reasons"]


def test_changes_list_both_sides_of_a_rename_and_fail_on_an_unknown_revision(tmp_path: Path) -> None:
    def git(*args: str) -> None:
        subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@t", *args], check=True)

    git("init", "-q")
    (tmp_path / "notes.md").write_text("a long enough body to be detected as a rename\n" * 5)
    git("add", ".")
    git("commit", "-qm", "base")
    git("mv", "notes.md", "moved.md")
    git("commit", "-qm", "head")
    assert dep_manifest.changes(tmp_path, "HEAD^1", "HEAD") == [("moved.md", None, None), ("notes.md", None, None)]
    with pytest.raises(subprocess.CalledProcessError):
        dep_manifest.changes(tmp_path, "missing", "HEAD")


@pytest.mark.usefixtures("bounded")
def test_workflow_execution_reads_env_every_producer_and_a_malformed_split_as_changed() -> None:
    def changed(before: dict[str, Any], after: dict[str, Any]) -> bool:
        return dep_manifest.workflow_execution_changed(yaml.safe_dump(before), yaml.safe_dump(after))

    jobs = {"unit": {"needs": ["a"]}, "unit-rerun": {"needs": ["split"]}, "split": {}, "a": {"x": 1}}
    base = {"env": {"A": "1"}, "jobs": jobs}
    assert changed(base, base) is False
    assert changed(base, {**base, "env": {"A": "2"}}) is True
    assert changed(base, {**base, "jobs": {**jobs, "a": {"x": 2}}}) is True
    assert changed(base, {**base, "jobs": {**jobs, "unit-rerun": {"needs": ["split"], "y": 1}}}) is True
    malformed = {"jobs": {"unit": {}, "split": "x"}}
    assert changed(malformed, malformed) is True


def test_a_python_file_under_the_workflows_folder_is_a_global_input() -> None:
    assert dep_manifest.global_input(".github/workflows/helper.py", None, None, 2) is True


def test_invalidation_reads_nested_test_files_and_every_change_after_a_test_file() -> None:
    tests = {
        "tests/sub/test_b.py::one": {"units": [], "files": [], "escapes": False},
        "tests/test_c.py::one": {"units": [0], "files": [], "escapes": False},
        "tests/test_d.py::one": {"units": [], "files": [], "escapes": False},
    }
    manifest = {"version": 2, "commit": "c", "units": ["hooks/sample.py::double"], "tests": tests}
    changed: list[tuple[str, str | None, str | None]] = [
        ("tests/sub/test_b.py", "", ""),
        ("hooks/sample.py", SOURCE, SOURCE.replace("value * 2", "value * 3")),
    ]
    assert dep_manifest.invalidated(manifest, changed) == ({"tests/sub/test_b.py::one", "tests/test_c.py::one"}, None)


def test_deselection_keys_files_by_path_and_needs_every_test_of_a_file() -> None:
    collected = ["tests/a.py::Case::one", "tests/a.py::Case::two", "tests/b.py::Case::one"]
    chosen = dep_manifest.deselect(["tests/a.py::Case::two", "tests/b.py::Case::one"], collected)
    assert chosen == {"tests": ["tests/a.py::Case::two", "tests/b.py::Case::one"], "files": ["tests/b.py"]}


def test_the_inputs_plugin_records_python_files_a_test_reads_as_data_but_not_its_imports(tmp_path):
    (tmp_path / "source.py").write_text("VALUE = 1\n")
    (tmp_path / "helper.py").write_text("VALUE = 2\n")
    (tmp_path / "module.py").write_text("VALUE = 3\n")
    (tmp_path / "test_sample.py").write_text(
        "from pathlib import Path\n"
        "MODULE = Path('module.py').read_text()\n"
        "def test_reads_source():\n    assert 'VALUE' in Path('source.py').read_text()\n"
        "def test_imports_helper():\n    import helper\n    assert helper.VALUE == 2\n"
        "def test_reads_bytes():\n    assert Path('source.py').read_bytes()\n"
    )
    (tmp_path / "test_unrelated.py").write_text("def test_other():\n    assert 2 + 2 == 4\n")
    out = tmp_path / "inputs"
    subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "tests.dep_inputs",
            "-p",
            "no:cacheprovider",
            "test_sample.py",
            "test_unrelated.py",
        ],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(ROOT), "DEP_INPUTS_DIR": str(out), "PYTEST_ADDOPTS": ""},
        check=True,
        capture_output=True,
    )
    rows = [json.loads(line) for report in out.glob("*.jsonl") for line in report.read_text().splitlines()]
    assert {row["test"]: row["files"] for row in rows} == {
        "test_sample.py::test_reads_source": ["module.py", "source.py"],
        "test_sample.py::test_imports_helper": ["module.py"],
        "test_sample.py::test_reads_bytes": ["module.py", "source.py"],
        "test_unrelated.py::test_other": [],
    }
