"""Live check that the installed readers of gate runs agree on the attempt of a gate that counts, asked over made up runs
held in memory: a skipped first attempt, a rerun and a cancelled run."""

from typing import Any

REPOSITORY = "owner/repository"
GATE: dict[str, Any] = {
    "event": "workflow_dispatch",
    "head_branch": "dev",
    "path": ".github/workflows/test.yml",
    "status": "completed",
    "repository": {"full_name": REPOSITORY},
}
SKIPPED = {**GATE, "run_attempt": 1, "conclusion": "skipped"}
STARTED = {**GATE, "run_attempt": 2, "conclusion": "failure"}
RERUN = {**GATE, "run_attempt": 3, "conclusion": "success"}
CANCELLED = {**GATE, "run_attempt": 2, "conclusion": "cancelled"}


def agreed() -> bool:
    """Whether a skipped first attempt counts for no reader, a cancelled run counts without a verdict, and only the
    attempt that starts a gate is taken for its start."""
    from scripts import ci_lost_runner, ci_test_plan, gate_attempt

    runs = (SKIPPED, STARTED, RERUN, CANCELLED)
    recorded = [ci_test_plan._recorded(run, REPOSITORY) for run in runs]  # pyright: ignore[reportPrivateUsage]
    return (
        [gate_attempt.counts(run) for run in runs] == recorded == [False, True, True, True]
        and [gate_attempt.answered(run) for run in runs] == [False, True, True, False]
        and [gate_attempt.follows_place(run) for run in runs] == [False, True, True, True]
        and [ci_lost_runner.decide(run, [])[0] for run in runs] == ["rerun", "rerun", "cancel", "rerun"]
    )
