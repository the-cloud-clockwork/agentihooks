"""The head of dev a gate run names, which the lab grades whole before a newer push: its own gate grade runs no test
unit, and by the time the gate run starts a newer push has often replaced the push of that head on the dev lane."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict
from typing import TYPE_CHECKING, Any

from scripts.ci_lab import retired_checks
from scripts.ci_lab.beside import LOGGER_NAME
from scripts.ci_lab.outcomes import DROPPED
from scripts.ci_lab.reconciliation import FRESH_MS
from scripts.ci_lab.store import PREFIX
from scripts.ci_lab.units import Priority
from scripts.ci_lab.waiting_heads import WAITING

if TYPE_CHECKING:
    from scripts.ci_lab.grade_state import State
    from scripts.ci_lab.intake import GradeRequest
    from scripts.ci_lab.scheduler import Scheduler
    from scripts.inbox.record_store import Commands

__all__ = ["again", "field", "hold", "named", "waits_behind"]


def field(repo: str) -> str:
    """Return the waiting field of the head a gate run names, beside the field of the newest push to dev."""
    return f"{repo}|dev|{int(Priority.PROMOTION)}|named"


def _whole(grade: Mapping[str, Any]) -> bool:
    """Whether a grade is one of a push to dev that ended or still runs."""
    ends = grade["conclusion"] or not grade["superseded"]
    return grade["class"] == "promotion" and grade["lane"] == "dev" and not grade.get("error") and bool(ends)


def _overtaken(state: State) -> bool:
    """Whether a grade lost a stats or mutant unit without a result."""
    from scripts.ci_lab import scheduler as s

    return any(slot.kind in s.MUTATION_KINDS and slot.outcome == DROPPED for slot in state.units.values())


def again(engine: Scheduler, name: str, run: str, replace: Callable[[State], dict[str, str]]) -> dict[str, str] | None:
    """Replace the grade a start from the waiting field of a named head found already there when that grade lost
    mutation units: end its open checks and return its unfinished jobs by unit; none when that grade stands."""
    state = engine.grade(run)
    if state is None or name != field(state.repo) or not _overtaken(state):
        return None
    for refused in retired_checks.cancel(
        engine, run, "a gate run named the head after its mutation units were dropped"
    ):
        logging.getLogger(LOGGER_NAME).warning(refused)
    return replace(state)


def _pushed(repo: str, head: str) -> str:
    return f"{PREFIX}dev-push:{repo}|{head}"


def _gated(repo: str, head: str) -> str:
    return f"{PREFIX}dev-named:{repo}|{head}"


def named(client: Commands, repo: str, head: str) -> bool:
    """Whether a gate run named this head within a day."""
    return bool(client.exists(_gated(repo, head)))


def hold(engine: Scheduler, request: GradeRequest, lane: str, now_ms: int) -> list[str]:
    """Remember a push to dev and a head a gate run names for a day. Hold the push of the head a gate request names
    again for a whole grade, in place of the head an earlier gate run named, and return the line that tells so; none for
    a head the lab saw no push of or one that has its whole grade. The push keeps its own base, so one head opens a
    second whole grade only when its first lost mutation units to a newer push."""
    if lane == "dev" and request.tier == Priority.PROMOTION:
        engine.client.set(_pushed(request.repo, request.head), json.dumps(asdict(request)), px=FRESH_MS)
        return []
    if request.gate:
        engine.client.set(_gated(request.repo, request.head), request.head, px=FRESH_MS)
    push = engine.client.get(_pushed(request.repo, request.head)) if request.gate else None
    if push is None:
        return []
    whole = [engine.grade(grade["run"]) for grade in engine.grades_of(request.head) if _whole(grade)]
    if any(state is None or not _overtaken(state) for state in whole):
        return []
    held = {"request": json.loads(push), "lane": "dev", "ref": "", "since": now_ms}
    engine.client.hset(WAITING, field(request.repo), json.dumps(held))
    return [f"received {request.head} on dev, named by a gate run"]


def waits_behind(names: Iterable[str], name: str, repo: str) -> bool:
    """Whether a waiting head of dev lets the head a gate run names go first."""
    return name != field(repo) and field(repo) in names
