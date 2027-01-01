"""Live check that the report of a failed mutation unit names how its run ended and its last output, with the values of
the run's environment masked, asked of the installed worker with a made up run, no sandbox and no network."""

import importlib
import json
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import Mock, patch

from scripts.feature_checks import loaded_modules

VALUE = "kept-out-of-the-report"
OUTPUT = f"collecting the probe\nthe probe failed with {VALUE}\n"
TOLD = "collecting the probe\nthe probe failed with ***"
LIMIT_S = 30.0
RUNNER = "scripts.ci_lab.run_mutation"
TEST_ONLY = ("pytest", "mutmut", "mutmut.utils", "mutmut.utils.format_utils", "mutmut.mutation", "mutmut.mutation.data")


def _reported(executors: Any, folder: Path, code: int | None) -> tuple[str, str | None]:
    """Return the outcome of a stats unit whose run ends with code, and the reason its report holds."""
    from scripts.ci_lab.sandbox import Outcome, PortAllocator
    from scripts.ci_lab.units import Unit
    from scripts.ci_lab.worker import Lease

    def run(argv: list[str], _timeout: float) -> Outcome:
        """Play the sandboxed run: leave its output, and its result when it passed."""
        log = folder / "log.txt"
        log.write_text(OUTPUT)
        if code == 0:
            Path(argv[-1]).write_text(json.dumps({"stats": []}))
        return Outcome(code, log, {"PROBE": VALUE})

    (folder / "built" / "bin").mkdir(parents=True, exist_ok=True)
    trees: Any = Mock()
    trees.lease.return_value = trees.own.return_value = (folder, False)
    trampolines: Any = Mock()
    trampolines.put.return_value = []
    pod = executors.Pod(executors.Trees(trees), folder, PortAllocator(1, 10, 10), {}, LIMIT_S, trampolines=trampolines)
    settings = executors.Mutation(folder / "cache", folder / "killers.json", LIMIT_S, 1)
    lease = Lease("job", "token", "head", Unit("stats", "probe", ("tests/test_probe.py",)), 1, 1, "base", "grader")
    with (
        patch.object(executors, "Sandbox", return_value=Mock(run=run)),
        patch.object(executors, "lockfile_digest", return_value="probe"),
        patch.object(executors.venvs, "venv_for", return_value=(folder / "built", False)),
    ):
        finished = executors.mutation(pod, settings, lease, folder)
    return finished.outcome, json.loads(finished.report.read_text()).get("reason")


def named() -> bool:
    """Whether a run that fails and one stopped at its limit are each reported with their end and masked output, while
    a run that passes is reported with no reason."""
    runner: Any = Mock(STATS="stats")
    runner.__name__ = RUNNER
    held = find_spec("pytest") and find_spec("mutmut")
    missing: dict[str, Any] = {} if held else {**{name: Mock() for name in TEST_ONLY}, RUNNER: runner}
    with TemporaryDirectory() as folder, loaded_modules.lent(missing):
        executors = importlib.import_module("scripts.ci_lab.executors")
        reports = [_reported(executors, Path(folder), code) for code in (3, None, 0)]
    return reports == [
        ("failed", f"exit code 3\n{TOLD}"),
        ("failed", f"stopped at its limit of 30 seconds\n{TOLD}"),
        ("passed", None),
    ]
