"""Live check that the installed promotion watch reports a red Sonar quality gate beside a lost test leg, and folds a
Sonar job that is red for the missing coverage alone."""

import json
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

SHARD = "unit (3.12, 9)"
TEST = "tests/test_probe.py::test_probe"
COVERAGE = "Require every shard's coverage"
MISSING = "Missing coverage for shard 9"
LOST = "The runner has lost communication with the server."


def _causes(sonar_steps: list[str], leg_step: str, leg_error: str, tests: set[str] | None) -> list[str]:
    """The names the watch reports for a failed test leg and a Sonar job that failed at ``sonar_steps``."""
    from scripts.swarm import github_reads, promotion_watch

    watch = cast(Any, promotion_watch)

    def job(name: str, steps: list[str]) -> dict[str, Any]:
        failed = [{"name": step, "conclusion": "failure"} for step in steps]
        return {"id": 9, "name": name, "conclusion": "failure", "check_run_url": f"check-runs/{name}", "steps": failed}

    def rest(caller: str, args: list[str], *_: object, **options: object) -> SimpleNamespace:
        message = MISSING if any("sonar" in arg for arg in args) else leg_error
        return SimpleNamespace(stdout=json.dumps({"annotation_level": "failure", "message": message}))

    jobs = {SHARD: job(SHARD, [leg_step]), "sonar": job("sonar", sonar_steps)}
    logs = {SHARD: tests}
    with patch.object(github_reads, "rest", side_effect=rest):
        found = [(name, watch.cause("/repo", each)) for name, each in jobs.items()]
    kept = watch.outages(found, jobs, logs)
    return [name for name, _ in watch.test_causes(kept, jobs, logs)]


def told_apart() -> bool:
    """Whether a red quality gate is a cause of its own beside a failed test and beside an outage, and missing coverage
    alone is one beside neither."""
    from scripts.swarm.promotion_watch import QUALITY_GATE_STEP, SETUP_STEP, TEST_STEP

    failed = (TEST_STEP, "Process completed with exit code 1.", {TEST})
    lost = (SETUP_STEP, LOST, None)
    return all(
        "sonar" in _causes([QUALITY_GATE_STEP, COVERAGE], *leg) and "sonar" not in _causes([COVERAGE], *leg)
        for leg in (failed, lost)
    )
