"""Live check that the CI lab agreement report reads four runs at once in large job pages and counts every job, asked of
the installed code over four made up gate runs."""

from threading import Barrier, BrokenBarrierError
from typing import Any
from urllib.parse import parse_qs, urlsplit

REPO = "probe/probe"
BASE = "b" * 40
RUNS = (4, 3, 2, 1)
JOBS = 102
READS = 3
WITHIN_S = 5


def _run(number: int) -> dict[str, Any]:
    return {
        "head_sha": str(number) * 40,
        "id": number,
        "run_attempt": 1,
        "display_title": f"Tests since {BASE}",
    }


def _job(number: int) -> dict[str, Any]:
    """One finished unit job of a run, the last of them failed."""
    return {
        "id": number,
        "name": f"unit (3.12, {number})",
        "status": "completed",
        "conclusion": "failure" if number == JOBS else "success",
        "completed_at": "2026-12-25T00:00:00Z",
    }


def quick() -> bool:
    """Whether the report opens four runs together, asks for the 102 jobs of each in at most three pages, and reports
    the runs newest first, each failed by its last job."""
    from scripts.ci_lab import shadow, shadow_report

    together = Barrier(len(RUNS))
    asked: list[str] = []

    def fetch(path: str) -> dict[str, Any]:
        if "/workflows/" in path:
            return {"workflow_runs": [_run(number) for number in RUNS]}
        if "/check-runs?" in path:
            return {"check_runs": []}
        asked.append(path)
        query = parse_qs(urlsplit(path).query)
        size, page = int(query["per_page"][0]), int(query["page"][0])
        if page == 1:
            together.wait(WITHIN_S)
        return {"jobs": [_job(number) for number in range(1, JOBS + 1)][(page - 1) * size : page * size]}

    sources = shadow.Sources(frozenset(), "probe")
    try:
        heads = shadow_report.collect(fetch, REPO, shadow_report.GATE, shadow.TESTS, sources, len(RUNS))
    except BrokenBarrierError:
        return False
    rows = [(head.run_id, head.actions.outcome) for head in heads]
    return rows == [(number, shadow.FAIL) for number in RUNS] and len(asked) <= READS * len(RUNS)
