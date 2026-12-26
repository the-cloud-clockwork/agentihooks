"""The one check for which attempt of a gate run on dev counts. A run made at the push only holds the place of its gate:
its first attempt ends skipped and CI starts the gate as attempt 2 of the same run. A gate can also be attempt 1."""

from collections.abc import Mapping
from typing import Any

EVENT = "workflow_dispatch"
STARTED = 2
ANSWERS = frozenset({"failure", "success"})


def counts(run: Mapping[str, Any]) -> bool:
    """Whether the listed attempt counts: one that ended skipped only held a place, a cancelled or open one counts."""
    return run.get("conclusion") != "skipped"


def answered(run: Mapping[str, Any]) -> bool:
    """Whether the listed attempt counts and ended with a verdict, so neither skipped nor cancelled."""
    return run.get("conclusion") in ANSWERS


def starts_gate(run: Mapping[str, Any]) -> bool:
    """Whether the attempt is the one that starts a gate behind the first attempt that held its place."""
    return run["event"] == EVENT and run["run_attempt"] == STARTED


def follows_place(run: Mapping[str, Any]) -> bool:
    """Whether the attempt began after the run was created, so the time between the two is no queue time."""
    return run["event"] == EVENT and run["run_attempt"] >= STARTED
