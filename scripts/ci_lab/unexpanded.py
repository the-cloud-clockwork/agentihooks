"""The failed grade of a head pushed to a lab grade ref that could not expand: GitHub does not hold the head, so
GET /grades/<sha> is where its failure shows."""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from typing import TYPE_CHECKING, Any

from scripts.ci_lab import evidence
from scripts.ci_lab.delivery import CLASSES
from scripts.ci_lab.digests import GradeInputs, grade_key
from scripts.ci_lab.intake import GradeRequest

if TYPE_CHECKING:
    from scripts.ci_lab.scheduler import Scheduler

__all__ = ["GRADER", "keep", "shown"]

GRADER = "unknown"


def keep(scheduler: Scheduler, request: GradeRequest, lane: str, ref: str, error: str) -> None:
    """Store the closed failed grade of a head, one per head, base and class, under a run no real grade takes since
    its grader is `GRADER`."""
    from scripts.ci_lab import scheduler as s

    inputs = GradeInputs(request.repo, request.head, request.base, CLASSES[request.tier], GRADER)
    state = s.State(
        run=grade_key(inputs),
        repo=request.repo,
        head=request.head,
        base=request.base,
        tier=int(request.tier),
        lane=lane,
        tree="",
        grader=GRADER,
        flags=s.Flags(),
        outputs={},
        skipped=[],
        conclusion="failure",
        posted={s.REQUIRED: ["completed", "failure"]},
        ref=ref,
        error=error,
    )
    scheduler.save(state)
    evidence.record(scheduler.objects, evidence.GradeEvidence(state.run, inputs, ()))


def shown(head: str, grades: Sequence[dict[str, Any]], waiting: Iterable[str]) -> list[dict[str, Any]]:
    """Return a commit's grades without each failed expansion whose class a held request is about to grade again or
    another grade, neither superseded nor expired, graded."""
    requests = [json.loads(raw)["request"] for raw in waiting]
    graded = {CLASSES[request["tier"]] for request in requests if request["head"] == head}
    graded.update(
        grade["class"]
        for grade in grades
        if not (grade.get("error") or grade.get("superseded") or grade.get("expired"))
    )
    return [grade for grade in grades if not (grade.get("error") and grade["class"] in graded)]
