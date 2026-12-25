"""The refusal of a head whose environment the lab's package cache cannot build.

Every unit of a head runs on the environment its lock names, so the first worker that names packages its cache lacks
answers for all of them. `end` ends every open unit of each live grade of that head at once, and `lines` is what each
check says of it.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from hooks.secrets import redact
from scripts.ci_lab import loads, rerun_rows
from scripts.ci_lab.outcomes import UNBUILT, UNGRADED, lost_units

if TYPE_CHECKING:
    from scripts.ci_lab.scheduler import Scheduler, Slot, State

__all__ = ["end", "lines"]


def _close(state: State, missing: str) -> None:
    """Refuse a grade for the missing packages, ending its open units and keeping every verdict it already has."""
    state.refusal = missing
    for slot in state.units.values():
        if not slot.outcome:
            slot.held, slot.outcome = False, UNBUILT


def end(scheduler: Scheduler, state: State) -> list[str]:
    """Refuse a live grade once one of its units ended unbuilt: drop the pending units of its head and end the open
    ones of this grade and of every other live grade of the head, which share those jobs, and ask the node cache for
    the packages of a head of the repository. The caller stores this grade. A unit another worker still runs is left to
    that worker, whose answer no grade reads, and is not tried again when its lease expires."""
    tried = next((slot for slot in state.units.values() if slot.outcome == UNBUILT), None)
    if tried is None or state.refusal or state.superseded:
        return []
    job = scheduler.queue.job(tried.job)
    missing = redact(job.crash if job else "", mode="strict") or "packages its worker did not name"
    queue = scheduler.queue
    rerun_rows.dropped(
        queue,
        scheduler.objects,
        state.head,
        lambda head: queue.retire([*queue.members(head, "pending"), *queue.members(head, "leased")]),
    )
    _close(state, missing)
    others: list[State] = []
    for found in scheduler.grades_of(state.head):
        expired = "expired" in found
        if expired or found["run"] == state.run or found["repo"] != state.repo or found["conclusion"]:
            continue
        other = scheduler.grade(found["run"])
        if other is not None and not (other.refusal or other.superseded):
            _close(other, missing)
            others.append(other)
    state.loading = loads.ask(scheduler, [state, *others])
    for other in others:
        other.loading = state.loading
        scheduler.save(other)
    return [f"refused {state.run}: the package cache lacks {missing}"]


def lines(refusal: str, neutral: bool, slots: Sequence[Slot], loading: int = 0) -> str:
    """Return the lines a check's summary adds for its units without a verdict: the refusal that names the missing
    packages when its grade ended units for them, with which try to load them it asked, 0 for none, and, on a check
    that concludes neutral, the units the lab lost."""
    lost = [slot.key for slot in slots if slot.outcome in UNGRADED and slot.outcome != UNBUILT]
    refused = refusal and any(slot.outcome == UNBUILT for slot in slots)
    rerun = "run agentihooks ci lab rerequest on this check run url, or push again, to grade the head."
    after = (
        f"The lab asked its node cache to load them, try {loading} of {loads.TRIES}, and grades the head again on its "
        f"own once every node holds them. With no newer check after half an hour the load failed: {rerun}"
        if loading
        else f"Once the cache holds the packages, {rerun}"
    )
    named = (
        f"\nThe lab refused this head: its environment needs packages the lab's package cache does not hold: {refusal}. "
        f"The lab ended its open units and tries none of them again. {after}"
    )
    return (named if refused else "") + (lost_units(lost) if neutral and lost else "")
