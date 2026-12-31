"""The head of dev a gate run names, which the lab grades whole before a newer push: its own gate grade runs no test
unit, and by the time the gate run starts a newer push has often replaced the push of that head on the dev lane."""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import asdict, replace
from typing import TYPE_CHECKING, Any

from scripts.ci_lab.units import Priority
from scripts.ci_lab.waiting_heads import WAITING

if TYPE_CHECKING:
    from scripts.ci_lab.intake import GradeRequest
    from scripts.ci_lab.scheduler import Scheduler

__all__ = ["field", "hold", "waits_behind"]


def field(repo: str) -> str:
    """Return the waiting field of the head a gate run names, beside the field of the newest push to dev."""
    return f"{repo}|dev|{int(Priority.PROMOTION)}|named"


def _whole(grade: Mapping[str, Any]) -> bool:
    """Whether a grade is one of a push to dev that ended or still runs."""
    ends = grade["conclusion"] or not grade["superseded"]
    return grade["class"] == "promotion" and grade["lane"] == "dev" and not grade.get("error") and bool(ends)


def hold(engine: Scheduler, request: GradeRequest, now_ms: int) -> list[str]:
    """Hold the head of a gate request for a whole grade on the dev lane, in place of the head an earlier gate run
    named, and return the line that tells so; none for another request, a head with no base yet or one that has its
    whole grade. The waiting push of the same head leaves the hash, since its other base would open a second grade."""
    if not request.gate or not request.base or any(_whole(grade) for grade in engine.grades_of(request.head)):
        return []
    named = replace(request, tier=Priority.PROMOTION, gate=False, asked_ms=0, named_base="")
    held = {"request": asdict(named), "lane": "dev", "ref": "", "since": now_ms}
    engine.client.hset(WAITING, field(request.repo), json.dumps(held))
    push = f"{request.repo}|dev|{int(Priority.PROMOTION)}"
    raw = engine.client.hget(WAITING, push)
    if raw is not None and json.loads(raw)["request"]["head"] == request.head:
        engine.client.hdel(WAITING, push)
    return [f"received {request.head} on dev, named by a gate run"]


def waits_behind(names: Iterable[str], name: str, repo: str) -> bool:
    """Whether a waiting head of dev lets the head a gate run names go first."""
    return name != field(repo) and field(repo) in names
