"""Live check that a static unit of the CI lab tells why it ended, played by the installed static run on stand in steps,
with no network, bubblewrap, pytest or chart tool, which a session's machine may lack."""

import importlib
import sys
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import Mock, patch

from scripts.feature_checks import loaded_modules

NAME = "semgrep/charts/api-rollouts-keep-one-pod-serving-without-surge-capacity"
STEP = "API rollouts"
GUARDED = 'python -c "import json" 2>/dev/null || python -m pip install absent\necho rolled\n'
EXPECTED = {
    GUARDED: (0, "rolled\n"),
    "echo cause\nexit 1\n": (1, "cause\n"),
    "exit 3\n": (3, f"Step {STEP} ended with exit code 3 and wrote no output.\n"),
}


def told() -> bool:
    """Whether a step that installs only what is missing passes, a red step with output keeps its log and a red step
    without output names its exit code."""
    missing: dict[str, Any] = {} if find_spec("pytest") else {"pytest": Mock()}
    with TemporaryDirectory() as folder, loaded_modules.lent(missing):
        run_static = importlib.import_module("scripts.ci_lab.run_static")
        sandbox = importlib.import_module("scripts.ci_lab.sandbox")
        static_gate = importlib.import_module("scripts.ci_lab.static_gates").StaticGate
        root = Path(folder)
        ports = sandbox.PortAllocator(41000, 41009, 10)
        settings = run_static.Settings(root, Path(sys.executable).parent.parent, ports, {}, 30.0)
        seen: dict[str, tuple[int | None, str]] = {}
        with patch.object(sandbox, "_bwrap", return_value=None):
            for script in EXPECTED:
                gate = static_gate(NAME, "semgrep/charts", STEP, ("python",), (), script, (".",), (".",))
                result = run_static.run(gate, root, root, root, settings)
                seen[script] = (result.code, result.log.read_text())
    return seen == EXPECTED
