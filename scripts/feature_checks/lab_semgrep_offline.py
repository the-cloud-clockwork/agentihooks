"""Live check that a static step of the installed CI lab runs Semgrep without the version request it has no network for."""

import importlib
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from types import ModuleType
from unittest.mock import patch

from scripts.feature_checks import loaded_modules

SECONDS = 30.0
RUNNER = "scripts.ci_mutation.runner"


def _run(command: Sequence[str], cwd: Path, timeout: float, log: Path, *_: object) -> tuple[int, int]:
    """Run the command into the log as the lab's own launcher does, whose module needs pytest, which a session lacks."""
    with log.open("wb") as output:
        return subprocess.run(command, cwd=cwd, stdout=output, stderr=output, timeout=timeout).returncode, 0


def kept() -> bool:
    """Whether a step run through the installed lab runner, outside bubblewrap, reads the version check switched off."""
    launcher = ModuleType(RUNNER)
    launcher.__dict__["measure_process"] = _run
    with loaded_modules.lent({}):
        sys.modules.setdefault(RUNNER, launcher)
        run_static = importlib.import_module("scripts.ci_lab.run_static")
        sandbox = importlib.import_module("scripts.ci_lab.sandbox")
        static_gate = importlib.import_module("scripts.ci_lab.static_gates").StaticGate

        step = 'echo "${SEMGREP_ENABLE_VERSION_CHECK:-unset}"\n'
        gate = static_gate("lint/probe", "lint", "Probe", ("semgrep",), (), step, (".",), (".",))
        with tempfile.TemporaryDirectory() as folder, patch.object(sandbox, "_bwrap", return_value=None):
            root = Path(folder)
            head, base, grader = (root / name for name in ("head", "base", "grader"))
            for tree in (head, base, grader):
                tree.mkdir()
            ports = sandbox.PortAllocator(20000, 20000, 1)
            settings = run_static.Settings(root, root / "venv", ports, {}, SECONDS)
            result = run_static.run(gate, head, base, grader, settings)
            return result.green and result.log.read_text() == "0\n"
