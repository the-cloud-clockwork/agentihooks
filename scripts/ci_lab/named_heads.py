"""The head of dev a gate run names, which the lab grades whole before a newer push: its own gate grade runs no test
unit, and by the time the gate run starts a newer push has often replaced the push of that head on the dev lane."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import asdict
from typing import TYPE_CHECKING, Any

from scripts.ci_lab import github_gate, retired_checks
from scripts.ci_lab.beside import LOGGER_NAME
from scripts.ci_lab.outcomes import DROPPED
from scripts.ci_lab.reconciliation import FRESH_MS
from scripts.ci_lab.store import PREFIX
from scripts.ci_lab.units import Priority
from scripts.ci_lab.waiting_heads import WAITING

if TYPE_CHECKING:
    from scripts.ci_lab.grade_state import State
    from scripts.ci_lab.inbox import Head
    from scripts.ci_lab.intake import GradeRequest
    from scripts.ci_lab.scheduler import Scheduler
    from scripts.inbox.record_store import Commands

__all__ = ["again", "field", "gave", "hold", "hold_green", "keeps", "named", "waits", "waits_behind"]
GAVE = f"{PREFIX}dev-gave"


def field(repo: str) -> str:
    """Return the waiting field of the head a gate run names, beside the field of the newest push to dev."""
    return f"{_beside(repo)}named"


def _beside(repo: str) -> str:
    """Return what every waiting field beside the one of the newest push to dev starts with."""
    return f"{repo}|dev|{int(Priority.PROMOTION)}|"


def _green(repo: str) -> str:
    return f"{_beside(repo)}green|"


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
    if state is None or not name.startswith(_beside(state.repo)) or not _overtaken(state):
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


def _wait(engine: Scheduler, repo: str, head: str, name: str, why: str, now_ms: int) -> list[str]:
    """Hold the push of a head again under a waiting field for a whole grade and return the line that tells so; none for
    a head the lab saw no push of or one that has its whole grade. The push keeps its own base, so one head opens a
    second whole grade only when its first lost mutation units to a newer push."""
    engine.client.set(_gated(repo, head), head, px=FRESH_MS)
    push = engine.client.get(_pushed(repo, head))
    if push is None:
        return []
    whole = [engine.grade(grade["run"]) for grade in engine.grades_of(head) if _whole(grade)]
    if any(state is None or not _overtaken(state) for state in whole):
        return []
    held = {"request": json.loads(push), "lane": "dev", "ref": "", "since": now_ms}
    engine.client.hset(WAITING, name, json.dumps(held))
    return [f"received {head} on dev, {why}"]


def hold(engine: Scheduler, request: GradeRequest, lane: str, now_ms: int) -> list[str]:
    """Remember a push to dev and a head a gate run names for a day, and hold the push of the head a gate request names
    for a whole grade, in place of the head an earlier gate run named."""
    if lane == "dev" and request.tier == Priority.PROMOTION:
        engine.client.set(_pushed(request.repo, request.head), json.dumps(asdict(request)), px=FRESH_MS)
        return []
    if not request.gate:
        return []
    return _wait(engine, request.repo, request.head, field(request.repo), "named by a gate run", now_ms)


def hold_green(engine: Scheduler, ended: Head, now_ms: int) -> list[str]:
    """Hold the push of a head whose gate ended green for a whole grade, in a place no other head takes. The place
    carries the time the end was recorded, so the same event read twice holds the head once."""
    repo, head = ended.event.repo, ended.event.head
    name = f"{_green(repo)}{ended.asked_ms:013d}|{head}"
    return _wait(engine, repo, head, name, "its gate ended green", now_ms)


def waits_behind(names: Iterable[str], name: str, repo: str) -> bool:
    """Whether a waiting head of dev lets another go first: the head whose gate ended green first, or, with no green
    head, the one a gate run names."""
    held = set(names)
    first = min((each for each in held if each.startswith(_green(repo))), default=field(repo))
    return name != first and first in held


def _decided(state: State) -> bool:
    """Whether every unit the required check of a grade folds has ended."""
    return all(state.units[ref].outcome for ref in github_gate.deciding(state))


def waits(engine: Scheduler, origins: Mapping[str, Mapping[str, Any]], request: GradeRequest, name: str) -> bool:
    """Whether a waiting push to dev under the field name waits for the live grade that holds the dev place: while
    that grade grades another head, except that the field of a head a gate waits for, named by a gate run or green,
    waits only until the required check of that grade has ended."""
    from scripts.ci_lab import scheduler as s

    run = engine.client.get(f"{s.LANES}{request.repo}|{s.DEV}|{int(Priority.PROMOTION)}")
    origin = origins.get(run)
    if origin is None or origin["head"] == request.head:
        return False
    if not name.startswith(_beside(request.repo)):
        return True
    state = engine.grade(run)
    return state is None or not _decided(state)


def keeps(engine: Scheduler, state: State) -> bool:
    """Keep a dev grade as it is when another head takes the dev place, and say so: the grade of a head a gate run
    named, not replaced, whose required check has ended while a unit of it is still open. Its jobs take the lag of
    the dev push class, so they lease behind every other job of that class, and its start is remembered for `gave`."""
    whole = state.tier == Priority.PROMOTION and state.lane == "dev" and not state.ref and not state.superseded
    unended = any(slot.job and not slot.outcome for slot in state.units.values())
    kept = whole and unended and named(engine.client, state.repo, state.head) and _decided(state)
    if kept:
        engine.queue.demote(state.head, int(Priority.PROMOTION))
        engine.client.hset(GAVE, state.run, str(state.started_ms))
    return kept


def gave(client: Commands, live: Collection[str], before_ms: int) -> list[str]:
    """Return the live dev grades that gave the dev place away and started at before_ms or earlier, and forget the
    ones no longer live, so a pass reads no grade document to find them."""
    held = client.hgetall(GAVE)
    for run in sorted(held.keys() - set(live)):
        client.hdel(GAVE, run)
    return sorted(run for run, started in held.items() if run in live and int(started) <= before_ms)
