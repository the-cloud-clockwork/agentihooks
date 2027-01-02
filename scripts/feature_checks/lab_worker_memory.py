"""Live check that the installed lab worker reports the memory its own process held beside a unit's peak and apart from
it, asked with a unit that ran nothing."""

import importlib
import json
import os
from contextlib import redirect_stderr
from importlib.util import find_spec
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import Mock

from scripts.feature_checks import loaded_modules
from scripts.feature_checks.lab_failed_unit_reason import RUNNER, TEST_ONLY


def named() -> bool:
    """Whether the report of a unit that ran nothing holds a peak of zero and the worker process with what it held, and
    the log names the unit's start and end."""
    runner: Any = Mock(STATS="stats")
    runner.__name__ = RUNNER
    held = find_spec("pytest") and find_spec("mutmut")
    missing: dict[str, Any] = {} if held else {**{name: Mock() for name in TEST_ONLY}, RUNNER: runner}
    said = StringIO()
    with TemporaryDirectory() as folder, loaded_modules.lent(missing), redirect_stderr(said):
        executors: Any = importlib.import_module("scripts.ci_lab.executors")
        sandbox: Any = importlib.import_module("scripts.ci_lab.sandbox")
        memory: Any = importlib.import_module("scripts.ci_lab.worker_memory")
        sandbox.take_peak()
        with memory.unit("probe", "job", "test"):
            report = json.loads(executors._report(Path(folder), {}).read_text())
    process = report["worker_process"]
    told = [json.loads(line.removeprefix(memory.PREFIX)) for line in said.getvalue().splitlines()]
    return (
        report["peak_memory_bytes"] == report["tree_peak_memory_bytes"] == 0
        and (process["worker"], process["pid"]) == ("probe", os.getpid())
        and process["high_water_bytes"] >= process["rss_bytes"] > 0
        and [(line["job"], line["stage"], line["event"]) for line in told]
        == [("job", "unit", "start"), ("job", "unit", "end")]
    )
