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

__all__ = ["GRADER", "CutShort", "clear", "keep", "shown"]

GRADER = "unknown"


class CutShort(ValueError):
    """A head whose start was begun and not finished `CUT_SHORT_STARTS` times in a row, by a process stopped or
    killed while it checked or expanded the head."""


def _run(request: GradeRequest) -> str:
    """Return the run of a head's failed expansion, one per head and class; no real grade takes it, since its base is
    empty and its grader is `GRADER`."""
    return grade_key(GradeInputs(request.repo, request.head, "", CLASSES[request.tier], GRADER))


def keep(scheduler: Scheduler, request: GradeRequest, lane: str, ref: str, error: str) -> None:
    """Store the closed failed grade of a head."""
    from scripts.ci_lab import scheduler as s

    state = s.State(
        run=_run(request),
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
    evidence.record(scheduler.objects, s.grade_evidence(state))


def clear(scheduler: Scheduler, request: GradeRequest) -> None:
    """Remove the failed grade of a head that now expands, so its later grade stands alone."""
    from scripts.ci_lab import scheduler as s

    run = _run(request)
    if scheduler.client.delete(s.GRADES + run):
        scheduler.objects.remove(evidence.head_prefix(request.head) + run)


def shown(head: str, grades: Sequence[dict[str, Any]], waiting: Iterable[str]) -> list[dict[str, Any]]:
    """Return a commit's grades without the failed expansion of each class a held request is about to grade again."""
    requests = [json.loads(raw)["request"] for raw in waiting]
    held = {CLASSES[int(request["tier"])] for request in requests if request["head"] == head}
    return [grade for grade in grades if not (grade.get("error") and grade["class"] in held)]
