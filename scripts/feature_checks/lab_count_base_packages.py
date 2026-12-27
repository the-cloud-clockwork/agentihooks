"""Live check that a package only a base's lock names reaches a process that starts in the base tree and none that starts
in the head tree, asked of the installed lab with a stand in installer, since a session's machine may lack pytest and
uv."""

import importlib
import os
import subprocess
import sys
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import Mock, patch

from scripts.feature_checks import loaded_modules

LOCKS = {"base": "kept==1.0\nci_lab_dropped==1.0\n", "head": "kept==1.0\n", "same": "kept==1.0\nci_lab_dropped==1.0\n"}
PICK = '#!/bin/sh\nshift 2\nexec "$@" --no-deps ci_lab_dropped==1.0\n'
UV = '#!/bin/sh\nwhile [ "$1" != --target ]; do shift; done\nmkdir "$2"\n: > "$2/ci_lab_dropped.py"\n'
PROBE = "import importlib.util; print(importlib.util.find_spec('ci_lab_dropped') is not None)"


def _finds(python: Path, cwd: Path) -> bool:
    ran = subprocess.run([str(python), "-c", PROBE], cwd=cwd, capture_output=True, text=True, check=True, timeout=30)
    return ran.stdout == "True\n"


def _seen(venvs: Any, root: Path, head: str) -> tuple[bool, bool]:
    """Whether a process in the base and one in the head find the package the base's lock names."""
    folder = root / f"unit-{head}"
    folder.mkdir()
    viewed = venvs.view(root / "venv", folder)
    build = venvs.Build(venvs.PortAllocator(1, 10, 10), {}, 30.0)
    venvs.lend_base(viewed, root / "base", root / head, "0" * 64, root / "venvs", build)
    python = viewed / "bin" / "python"
    return _finds(python, root / "base"), _finds(python, root / head)


def lent_to_the_base_alone() -> bool:
    missing: dict[str, Any] = {} if find_spec("pytest") else {"pytest": Mock()}
    with TemporaryDirectory() as made, loaded_modules.lent(missing):
        venvs = importlib.import_module("scripts.ci_lab.venvs")
        root = Path(made).resolve()
        for name, lock in LOCKS.items():
            path = root / name / venvs.LOCKFILE
            path.parent.mkdir(parents=True)
            path.write_text(lock)
        tools = root / "bin"
        tools.mkdir()
        for name, text in (("pick", PICK), ("uv", UV)):
            (tools / name).write_text(text)
            (tools / name).chmod(0o755)
        subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(root / "venv")], check=True, timeout=60)
        path = f"{tools}{os.pathsep}{os.environ.get('PATH', os.defpath)}"
        with patch.dict(os.environ, {"PATH": path}), patch.object(venvs, "BASE_ONLY", tools / "pick"):
            return _seen(venvs, root, "head") == (True, False) and _seen(venvs, root, "same") == (False, False)
