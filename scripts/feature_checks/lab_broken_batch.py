"""Live check that the CI lab passes no test batch whose run broke, asked of the installed test runner with a stand in
for its sandbox, since a session's machine may lack pytest and bubblewrap."""

import importlib
import json
from collections.abc import Sequence
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch

from scripts.feature_checks import loaded_modules

MODULE = "tests/test_plant.py"
EMPTY: dict[str, Any] = {"collected": True, "unfinished": []}
RUNS: tuple[tuple[int, dict[str, Any] | None, str], ...] = (
    (5, EMPTY, "passed"),
    (0, EMPTY, "passed"),
    (5, None, "failed"),
    (5, {"collected": False, "unfinished": []}, "failed"),
    (0, {"collected": True, "unfinished": [f"{MODULE}::test_one"]}, "failed"),
)


def told_apart() -> bool:
    """Whether a file without tests and a finished run pass, while a run that recorded no collection or left a
    collected test unended fails, whatever code pytest exited with."""
    missing: dict[str, Any] = {} if find_spec("pytest") else {"pytest": Mock()}
    with loaded_modules.lent(missing):
        run_tests = importlib.import_module("scripts.ci_lab.run_tests")
        return all(_outcome(run_tests, code, record) == expected for code, record, expected in RUNS)


def _outcome(run_tests: Any, code: int, record: dict[str, Any] | None) -> str:
    def sandbox(root: Path, tree: Path, ports: object, environment: dict[str, str], bound: object) -> SimpleNamespace:
        def run(command: Sequence[str], timeout: float, net: bool) -> SimpleNamespace:
            path = Path(command[command.index("--batch-record") + 1])
            if record is not None:
                path.write_text(json.dumps(record))
            log = path.parent / "log.txt"
            log.write_text("ran\n")
            return SimpleNamespace(code=code, log=log)

        return SimpleNamespace(run=run)

    def view(venv: Path, folder: Path) -> Path:
        (folder / "venv").mkdir()
        return folder / "venv"

    with TemporaryDirectory() as folder:
        root = Path(folder)
        lab = run_tests.Lab(root, Mock(), {}, {"tests": {}}, root / "flakes.jsonl", 1.0, False)
        venvs = SimpleNamespace(view=view, grade=Mock())
        with patch.object(run_tests, "Sandbox", sandbox), patch.object(run_tests, "venvs", venvs):
            return run_tests.run((MODULE,), root, root, 1, lab).outcome
