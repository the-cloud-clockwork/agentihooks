"""Live check that the installed merge pass logs the count and seconds of each of its parts, and that a pass past its
lane names the watch it left out with its reason, asked of both over a pass held in memory."""

import json
from collections.abc import Callable
from contextlib import redirect_stderr
from io import StringIO
from itertools import count
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock, patch

SLUG = "probe"
WATCH = "stall watch"
OTHER = "size pass"
PARTS = {
    "named landed fixes": 1,
    "unnamed landed fixes": 1,
    "merged pull requests": 1,
    "unmergeable pull requests": 1,
    "advances": 1,
    "dependents": 1,
}


def _lines(event: str, act: Callable[[], object]) -> list[dict[str, Any]]:
    """The ``event`` lines ``act`` wrote to stderr."""
    out = StringIO()
    with redirect_stderr(out):
        act()
    found = [json.loads(line) for line in out.getvalue().splitlines() if line.startswith("{")]
    return [line for line in found if line.get("event") == event]


def _merge_pass() -> None:
    """One merge pass with a task in each part, whose parts change nothing and take one second of its clock each."""
    from scripts.swarm import fresh_proof, ready

    fresh = {"state": "open", "awaiting": fresh_proof.FRESH}
    rows: dict[str, dict[str, Any]] = {
        "named": {**fresh, fresh_proof.FIELD: "a-check"},
        "unnamed": fresh,
        "merged": {"state": "pr", "pr_url": "merged"},
        "unmergeable": {"state": "pr", "pr_url": "unmergeable"},
        "released": {"state": "pr", "awaiting": ready.AWAITING, "claimed_by": SLUG},
        "dependent": {"state": "claimed", "depends_on": ["merged"], "pr_url": "dependent"},
    }
    pulls = {
        "merged": SimpleNamespace(state="MERGED", merge_problem=""),
        "unmergeable": SimpleNamespace(state="OPEN", merge_problem="conflicts"),
    }

    def close(run: Any, seen: Any, row: Any, closed: set[str]) -> list[str]:
        closed.add("merged")
        return []

    with (
        patch.object(ready, "monotonic", side_effect=count()),
        patch.object(ready, "record", return_value={"agent": SLUG}),
        patch.object(ready, "_close_fresh", return_value=[]),
        patch.object(ready, "_close_merged", side_effect=close),
        patch.object(ready, "_unmergeable", return_value=[]),
        patch.object(ready, "_advance", return_value=[]),
    ):
        ready.merge_pass(ready.Pass(MagicMock(), SLUG, MagicMock(), pulls.get, pulls.get, 1), rows)


def _late_pass() -> None:
    """One recording pass past its lane, holding a watch and a step no line is written for."""
    from scripts.feature_checks.tick_completed_before_record import Step
    from scripts.swarm import timing
    from scripts.tick import engine, pool
    from scripts.tick.deadline import Deadline
    from scripts.tick.step import Context, Result, View

    steps = [Step(name, lambda ctx: Result()) for name in (WATCH, OTHER)]
    view = cast(View, SimpleNamespace())
    token = timing.PASS.set({"pass_id": SLUG, "start_ms": 1000, "failed_steps": []})
    try:
        with (
            patch.object(timing, "append_record"),
            patch.object(timing, "append_step"),
            patch.object(timing, "step_ended"),
            timing.tick(SLUG, object()),
            pool.running(critical_s=0.0),
        ):
            engine.run_graph(steps, Context(view, Deadline.after(10.0)))
    finally:
        timing.PASS.reset(token)


def told() -> bool:
    """Whether one merge pass names all its parts with their counts and seconds, and one pass past its lane names the
    left out watch alone with its reason."""
    parts = _lines("swarm_merge_pass_parts", _merge_pass)
    left = _lines("swarm_tick_step_left_out", _late_pass)
    return (
        [{name: part["count"] for name, part in line["parts"].items()} for line in parts] == [PARTS]
        and all(part["seconds"] == 1 for part in parts[0]["parts"].values())
        and [(line["step"], line["reason"]) for line in left] == [(WATCH, "skipped")]
    )
