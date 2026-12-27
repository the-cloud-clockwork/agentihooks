"""Live check that the installed test planner counts the job listing and the wait for the record's download as two
steps, and refuses a damaged record. It plays GitHub's part itself, so it needs no network."""

import json
from typing import Any
from unittest.mock import patch

from scripts import ci_test_plan

REPOSITORY = "owner/repo"
RUN = 1
STEPS = ["read the jobs of a run", "wait for the download of its record"]


def _searched() -> tuple[list[str], bool]:
    """The steps the search told of up to a damaged record, and whether it refused that record."""
    told: list[str] = []
    run: dict[str, Any] = {
        "id": RUN,
        "run_attempt": 1,
        "event": "push",
        "head_branch": "dev",
        "head_sha": "1" * 40,
        "status": "completed",
        "updated_at": "2026-01-01T00:00:00Z",
        "path": ".github/workflows/test.yml",
        "repository": {"full_name": REPOSITORY},
    }

    def artifacts(_: str) -> tuple[list[dict[str, Any]], int]:
        names = [ci_test_plan.PACKED, *ci_test_plan.COVERAGE]
        return [{"id": 1, "name": name, "expired": False} for name in names], 1

    def jobs(*_: object) -> list[dict[str, Any]]:
        return [{"name": name, "conclusion": "success"} for name in ci_test_plan.UNIT_JOBS]

    with (
        patch.object(ci_test_plan, "_api", return_value=json.dumps({"workflow_runs": [run]}).encode()),
        patch.object(ci_test_plan, "_artifacts", artifacts),
        patch.object(ci_test_plan, "read_jobs", jobs),
        patch.object(ci_test_plan, "_record", return_value=b"damaged"),
    ):
        try:
            ci_test_plan.find_record(REPOSITORY, "2026-01-02T00:00:00Z", ended=told.append)
        except ci_test_plan.UnusableRecord:
            return told, True
    return told, False


def holds() -> bool:
    told, refused = _searched()
    return refused and [name for name in told if name in STEPS] == STEPS
