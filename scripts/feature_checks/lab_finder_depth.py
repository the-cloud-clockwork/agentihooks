"""Live check that a lab unit's python fills a partial copy of the project from the graded tree no deeper than an
editable install does, asked of the installed lab with a small tree, since a session's machine may lack pytest."""

import importlib
import subprocess
import sys
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import Mock

from scripts.feature_checks import loaded_modules

TREE = ("scripts/__init__.py", "scripts/graded.py", "scripts/lab/__init__.py", "scripts/lab/nested.py")
COPY = ("scripts/__init__.py", "scripts/lab/__init__.py")
NAMES = ("scripts.graded", "scripts.lab.nested")
PROBE = f"from importlib.util import find_spec; print([find_spec(name) is not None for name in {NAMES!r}])"


def _found(python: Path, cwd: Path) -> str:
    command = [str(python), "-c", PROBE]
    ran = subprocess.run(command, cwd=cwd, env={}, capture_output=True, text=True, check=True, timeout=30)
    return ran.stdout.strip()


def as_an_editable_install() -> bool:
    missing: dict[str, Any] = {} if find_spec("pytest") else {"pytest": Mock()}
    with TemporaryDirectory() as made, loaded_modules.lent(missing):
        venvs = importlib.import_module("scripts.ci_lab.venvs")
        root = Path(made).resolve()
        for folder, files in (("tree", TREE), ("copy", COPY), ("elsewhere", ()), ("unit", ())):
            (root / folder).mkdir()
            for name in files:
                (root / folder / name).parent.mkdir(parents=True, exist_ok=True)
                (root / folder / name).touch()
        subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(root / "venv")], check=True, timeout=60)
        with venvs.graded(root / "venv", root / "tree", root / "unit") as viewed:
            python = viewed / "bin" / "python"
            return (_found(python, root / "elsewhere"), _found(python, root / "copy")) == (
                "[True, True]",
                "[True, False]",
            )
