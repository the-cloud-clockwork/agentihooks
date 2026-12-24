"""A lab test unit finds the project's packages in the tree it grades, never the copy its venv was built with."""

from pathlib import Path

import pytest

from scripts.ci_lab import run_tests
from tests.ci_lab.test_run_tests import _lab, _manifest, _tree, _venv, bubblewrap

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
