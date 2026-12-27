"""Live check that the CI lab ends a hung test at its own limit as the unit legs do, asked of the installed test runner
with a stand in for its sandbox, since a session's machine may lack pytest and bubblewrap."""

import importlib
from collections.abc import Sequence
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch

from scripts.feature_checks import loaded_modules

METHOD = "--timeout-method=thread"
PLUGIN = "tests.ci_leg_evidence"
STACK = "Fatal Python error: Segmentation fault\n"


def ended() -> bool:
    """Whether a lab batch runs with the thread limit, the leg evidence plugin and appended coverage, keeps the method
    out of the arguments every test key holds, and adds the stack of a native crash to its log."""
    missing: dict[str, Any] = {} if find_spec("pytest") else {"pytest": Mock()}
    seen: list[str] = []

    def sandbox(root: Path, tree: Path, ports: object, environment: dict[str, str], bound: object) -> SimpleNamespace:
        def run(command: Sequence[str], timeout: float, net: bool) -> SimpleNamespace:
            seen.extend(command)
            evidence = Path(environment["CI_LEG_EVIDENCE"])
            evidence.mkdir()
            (evidence / "native-timeout-1.txt").write_text(STACK)
            log = evidence.parent / "log.txt"
            log.write_text("ran\n")
            return SimpleNamespace(code=1, log=log)

        return SimpleNamespace(run=run)

    def view(venv: Path, folder: Path) -> Path:
        (folder / "venv").mkdir()
        return folder / "venv"

    with TemporaryDirectory() as folder, loaded_modules.lent(missing):
        run_tests = importlib.import_module("scripts.ci_lab.run_tests")
        root = Path(folder)
        lab = run_tests.Lab(root, Mock(), {}, {"tests": {}}, root / "flakes.jsonl", 1.0, False)
        venvs = SimpleNamespace(view=view, grade=Mock())
        with patch.object(run_tests, "Sandbox", sandbox), patch.object(run_tests, "venvs", venvs):
            attempt = run_tests._attempt(("tests/t.py::test_hung",), root, root, 1, lab)
        log = attempt.log.read_text()
        keyed = METHOD in run_tests.PYTEST_INVOCATION
    return not keyed and {METHOD, PLUGIN, "--cov-append"} <= set(seen) and log == f"ran\n{STACK}"
