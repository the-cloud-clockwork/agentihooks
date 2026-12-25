"""What the lab's `Gate — Required` on a promotion to main judges: the groups the base lists as authoritative, no other.

Every other group stays with GitHub's own run, which the promotion waits for too, and the check text names its steps.
"""

from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from typing import TypeVar

from scripts.ci_lab.delivery import posts_gate
from scripts.ci_lab.intake import GradeRequest
from scripts.ci_lab.static_gates import StaticGate

__all__ = ["flagged", "line", "ready", "share"]

Units = TypeVar("Units")


def _group(name: str) -> str:
    return name.partition("/")[0]


def flagged(request: GradeRequest, fetch: Callable[[str], object], git: Callable[..., str]) -> bool:
    """Return whether the request is a promotion whose tree asks the lab for the gate of main."""
    if not request.promotion:
        return False
    fetch(request.promotion)
    return posts_gate(git, request.head, request.promotion)


def ready(
    listed: Collection[str], gates: Mapping[str, Sequence[object]], steps: Iterable[StaticGate], left_out: Iterable[str]
) -> bool:
    """Return whether the listed groups can decide the gate: there is one, each has a unit to grade, the lab can run
    every step of each, and the graded commit removed none of them, since a commit could otherwise pass by removing a
    check with its script."""
    graded = {_group(job) for job, units in gates.items() if units}
    ungraded = {_group(step.job) for step in steps if step.missing} | {_group(name) for name in left_out}
    return bool(listed) and graded.issuperset(listed) and ungraded.isdisjoint(listed)


def share(
    steps: Iterable[StaticGate], gates: Mapping[str, Units], excluded: Collection[str], deciding: Collection[str] | None
) -> tuple[dict[str, Units], tuple[str, ...]]:
    """Return the units the lab grades by job and the steps only GitHub's own run grades: the excluded ones, those the
    lab cannot run and, given the groups that decide the gate of main, every step of another group."""

    def kept(job: str) -> bool:
        return deciding is None or _group(job) in deciding

    left = tuple(step.name for step in steps if step.missing or step.name in excluded or not kept(step.job))
    return {job: units for job, units in gates.items() if kept(job)}, left


def line(steps: Iterable[str], job: str = "") -> str:
    """Return the line a check's summary adds for the steps of its job, or of every job when none is given, that only
    GitHub's own run grades, empty when there are none."""
    named = [name for name in steps if not job or _group(name) == job]
    return f"\nThe lab leaves these steps to GitHub's own run: {', '.join(named)}." if named else ""
