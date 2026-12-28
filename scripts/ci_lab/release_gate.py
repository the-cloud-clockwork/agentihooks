"""What the lab's `Gate — Required` on a promotion to main judges: the groups the base lists as authoritative, no other.

Every other group stays with GitHub's own run, which the promotion waits for too, and the check text names its steps. The
lab posts that gate only when the promoted tree leaves each such group the gate needs to that run with a reason, and the
text of every required check names the jobs the lab graded nothing of.
"""

from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from typing import Any, TypeVar

from scripts.ci_lab.checks import GATE_REQUIRED
from scripts.ci_lab.delivery import DELIVERY, left_to_gate_run, posts_gate
from scripts.ci_lab.intake import GradeRequest
from scripts.ci_lab.lab_inputs import MissingLabInputs
from scripts.ci_lab.static_gates import WORKFLOW, StaticGate

__all__ = ["flagged", "line", "needs", "not_graded", "ready", "share", "ungraded"]

GATE_JOB = "gate-required"

Units = TypeVar("Units")




def _group(name: str) -> str:
    return name.partition("/")[0]


def needs(workflows: Mapping[str, Any]) -> dict[str, bool]:
    """Return every job of the Tests workflow but the one that sums up the gate, with whether that one needs it."""
    tests: Mapping[str, Any] = workflows.get(WORKFLOW.name, {})
    jobs: Mapping[str, Any] = tests.get("jobs") or {}
    gate: Mapping[str, Any] = jobs.get(GATE_JOB) or {}
    needed: Sequence[str] = gate.get("needs") or ()
    held = {needed} if isinstance(needed, str) else set(needed)
    return {job: job in held for job in jobs if job != GATE_JOB}


def flagged(
    request: GradeRequest,
    fetch: Callable[[str], object],
    git: Callable[..., str],
    listed: Collection[str],
    workflows: Callable[[], Iterable[Mapping[str, Any]]],
) -> bool:
    """Return whether the request is a promotion whose tree asks the lab for the gate of main and whose every job the
    gate needs, in each of the workflows, the lab decides or that tree leaves to GitHub's own run. A workflow whose
    gate needs no job decides nothing. A refusal is printed with its cause."""
    if not request.promotion:
        return False
    fetch(request.promotion)
    if DELIVERY not in git("ls-tree", "--name-only", request.head, DELIVERY).splitlines():
        raise MissingLabInputs(f"{request.repo} lacks lab inputs at {request.head}: {DELIVERY}")
    if not posts_gate(git, request.head, request.promotion):
        return False
    needed = [{job for job, held in needs(files).items() if held} for files in workflows()]
    unanswered = set[str]().union(*needed) - {*listed, *left_to_gate_run(git, request.head)}
    if all(needed) and not unanswered:
        return True
    cause = f"neither graded nor left to GitHub: {', '.join(sorted(unanswered))}" if unanswered else "no gate to read"
    print(f"the lab does not decide the release {request.head}: {cause}", flush=True)
    return False


def ungraded(workflows: Mapping[str, Any], gates: Mapping[str, Sequence[object]]) -> dict[str, bool]:
    """Return the jobs of the Tests workflow that hold no unit of the grade, with whether the gate needs each."""
    graded = {_group(job) for job, units in gates.items() if units}
    return {job: needed for job, needed in needs(workflows).items() if job not in graded}


def not_graded(jobs: Mapping[str, bool]) -> tuple[str, str]:
    """Return what the title and the summary of the required check add for the jobs the lab did not grade, both empty
    when there are none."""
    needed, others = [job for job, held in jobs.items() if held], [job for job, held in jobs.items() if not held]
    rows = ((f"though {GATE_REQUIRED} needs them", needed), ("other jobs", others))
    lines = [f"\nNot graded by the lab, {what} ({len(names)}): {', '.join(names)}." for what, names in rows if names]
    return f", needed jobs not graded: {len(needed)}" if needed else "", "".join(lines)


def ready(
    listed: Collection[str], gates: Mapping[str, Sequence[object]], steps: Iterable[StaticGate], left_out: Iterable[str]
) -> bool:
    """Return whether the listed groups can decide the gate: there is one, each has a unit to grade, the lab can run
    every step of each, and the graded commit removed none of them, since a commit could otherwise pass by removing a
    check with its script."""
    graded = {_group(job) for job, units in gates.items() if units}
    partial = {_group(step.job) for step in steps if step.missing} | {_group(name) for name in left_out}
    return bool(listed) and graded.issuperset(listed) and partial.isdisjoint(listed)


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
