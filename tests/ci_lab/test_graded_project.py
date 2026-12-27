"""A lab test unit finds the project's packages in the tree it grades, never the copy its venv was built with."""

from pathlib import Path

import coverage
import pytest

from scripts.ci_lab import run_tests, venvs
from scripts.feature_checks import lab_finder_depth
from scripts.swarm import fresh_proof
from tests.ci_lab.test_run_tests import VENV, _lab, _manifest, _tree, _venv, bubblewrap

__all__ = ["bubblewrap"]

TEST = "tests/test_children.py"
CHILDREN = """import subprocess
import sys
import sysconfig


def _child(folder, *options):
    code = f"import sys; sys.path.append({sysconfig.get_path('purelib')!r}); "
    code += "import importlib.util; print(importlib.util.find_spec('scripts') is None)"
    if not options:
        code = "from scripts import graded; print(graded.VALUE)"
    ran = subprocess.run([sys.executable, *options, "-c", code], cwd=folder, capture_output=True, text=True)
    return ran.stdout.strip() or ran.stderr


def test_a_child_outside_the_tree_imports_the_graded_module(tmp_path):
    assert _child(tmp_path) == "graded"


def test_a_child_in_a_partial_copy_finds_the_module_the_copy_lacks(tmp_path):
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "__init__.py").write_text("")
    assert _child(tmp_path) == "graded"


def test_site_packages_hold_no_copy_of_the_project(tmp_path):
    assert _child(tmp_path, "-I", "-S") == "True"
"""


@pytest.mark.feature("lab-unit-imports-graded-project")
def test_a_unit_and_its_children_import_the_project_from_the_graded_tree(tmp_path: Path) -> None:
    venv, purelib = _venv(tmp_path)
    (purelib / "scripts").mkdir()
    (purelib / "scripts" / "__init__.py").write_text("")
    (purelib / "scripts" / "graded.py").write_text("VALUE = 'image'\n")
    files = {TEST: CHILDREN, "scripts/__init__.py": "", "scripts/graded.py": "VALUE = 'graded'\n"}
    tree = _tree(tmp_path / "tree", files)

    verdict = run_tests.run((TEST,), tree, venv, 1, _lab(tmp_path, _manifest({}), {}))

    assert (verdict.outcome, verdict.attempts, len(verdict.durations)) == ("passed", 1, 3), verdict.log.read_text()
    assert (purelib / "scripts" / "graded.py").read_text() == "VALUE = 'image'\n"
    assert sorted(path.name for path in purelib.iterdir() if "graded" in path.name) == []


DEEPER = """import subprocess
import sys


def test_a_nested_package_of_a_partial_copy_is_not_filled_from_the_tree(tmp_path):
    (tmp_path / "scripts" / "lab").mkdir(parents=True)
    (tmp_path / "scripts" / "__init__.py").write_text("")
    (tmp_path / "scripts" / "lab" / "__init__.py").write_text("")
    command = [sys.executable, "-c", "from scripts import graded; import scripts.lab.nested"]
    ran = subprocess.run(command, cwd=tmp_path, capture_output=True, text=True)
    assert "No module named 'scripts.lab.nested'" in ran.stderr
"""


@pytest.mark.feature("lab-unit-imports-graded-project")
def test_a_partial_copy_is_filled_no_deeper_than_an_editable_install_fills_it(tmp_path: Path) -> None:
    venv, _ = _venv(tmp_path)
    test = "tests/test_deeper.py"
    empty = dict.fromkeys(("scripts/__init__.py", "scripts/graded.py", "scripts/lab/__init__.py"), "")
    files = {test: DEEPER, **empty, "scripts/lab/nested.py": ""}

    verdict = run_tests.run((test,), _tree(tmp_path / "tree", files), venv, 1, _lab(tmp_path, _manifest({}), {}))

    assert (verdict.outcome, verdict.attempts) == ("passed", 1), verdict.log.read_text()


@pytest.mark.feature("lab-unit-imports-graded-project")
def test_the_registered_check_tells_the_depth_the_finder_fills_whatever_the_session_adds_to_the_module_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "scripts" / "lab").mkdir(parents=True)
    (tmp_path / "scripts" / "__init__.py").touch()
    (tmp_path / "scripts" / "lab" / "__init__.py").touch()
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    monkeypatch.setenv("PYTHONSAFEPATH", "1")
    assert fresh_proof.CHECKS["lab-finder-as-editable-install"] is lab_finder_depth.as_an_editable_install
    assert lab_finder_depth.as_an_editable_install()


@pytest.mark.feature("lab-unit-imports-graded-project")
@pytest.mark.parametrize("depth", [2, 4], ids=["no child", "any depth"])
def test_the_registered_check_fails_once_the_finder_fills_less_or_more(
    monkeypatch: pytest.MonkeyPatch, depth: int
) -> None:
    source = venvs.FINDER_SOURCE.replace("len(parts) < 3", f"len(parts) < {depth}")
    assert source != venvs.FINDER_SOURCE
    monkeypatch.setattr(venvs, "FINDER_SOURCE", source)
    assert not lab_finder_depth.as_an_editable_install()


NAMED = """import subprocess


def test_a_command_found_by_name_runs_the_graded_code(tmp_path):
    ran = subprocess.run(["graded-tool"], cwd=tmp_path, capture_output=True, text=True)
    assert ran.stdout.strip() == "graded", ran.stderr
"""


@pytest.mark.feature("lab-unit-imports-graded-project")
def test_a_console_script_of_the_venv_runs_the_graded_code_in_a_unit(tmp_path: Path) -> None:
    venv, purelib = _venv(tmp_path)
    (purelib / "scripts").mkdir()
    (purelib / "scripts" / "__init__.py").write_text("")
    (purelib / "scripts" / "graded.py").write_text("VALUE = 'image'\n")
    script = f"#!{venv}/bin/python\nfrom scripts.graded import VALUE\nprint(VALUE)\n"
    (venv / "bin" / "graded-tool").write_text(script)
    (venv / "bin" / "graded-tool").chmod(0o755)
    test = "tests/test_named.py"
    files = {test: NAMED, "scripts/__init__.py": "", "scripts/graded.py": "VALUE = 'graded'\n"}

    verdict = run_tests.run((test,), _tree(tmp_path / "tree", files), venv, 1, _lab(tmp_path, _manifest({}), {}))

    assert (verdict.outcome, verdict.attempts) == ("passed", 1), verdict.log.read_text()
    assert (venv / "bin" / "graded-tool").read_text() == script


@pytest.mark.feature("lab-unit-coverage-stays-its-own")
def test_a_head_without_its_coverage_configuration_fails_and_names_the_file(tmp_path: Path) -> None:
    test = "tests/test_green.py"
    tree = _tree(tmp_path / "tree", {test: "def test_green():\n    pass\n"})
    (tree / run_tests.COVERAGE_CONFIG).unlink()

    verdict = run_tests.run((test,), tree, VENV, 1, _lab(tmp_path, _manifest({}), {}))

    assert verdict.outcome == "failed"
    assert run_tests.COVERAGE_CONFIG in verdict.log.read_text()


NESTED = """import os
import subprocess
import sys

import pytest


@pytest.mark.parametrize("number", range(4))
def test_a_nested_coverage_session_passes(tmp_path, number):
    from scripts.graded import value

    (tmp_path / "test_inner.py").write_text("def test_inner():\\n    pass\\n")
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--cov=.", "test_inner.py"]
    environment = {name: text for name, text in os.environ.items() if not name.startswith("PYTEST_")}
    ran = subprocess.run(command, cwd=tmp_path, env=environment, capture_output=True, text=True)
    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert (tmp_path / ".coverage").is_file()
    assert value() == 1
"""


@pytest.mark.feature("lab-unit-coverage-stays-its-own")
def test_a_test_that_runs_its_own_coverage_session_leaves_the_unit_its_coverage_data(tmp_path: Path) -> None:
    test = "tests/test_nested.py"
    graded = "def value():\n    return 1\n"
    tree = _tree(tmp_path / "tree", {test: NESTED, "scripts/__init__.py": "", "scripts/graded.py": graded})

    verdict = run_tests.run((test,), tree, VENV, 2, _lab(tmp_path, _manifest({}), {}))

    assert (verdict.outcome, verdict.attempts, len(verdict.durations)) == ("passed", 1, 4), verdict.log.read_text()
    data = coverage.CoverageData(str(verdict.coverage))
    data.read()
    assert any(path.endswith("scripts/graded.py") for path in data.measured_files())
    assert any(context.startswith(f"{test}::") for context in data.measured_contexts())
