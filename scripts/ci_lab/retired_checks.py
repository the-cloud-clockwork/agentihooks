"""The check runs of a grade the scheduler retires: each one still open on GitHub ends as cancelled with the reason, before
the grade's record is deleted, unless another live grade of the head feeds the same check."""

from __future__ import annotations

from collections.abc import Collection
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

from scripts.ci_lab.checks import GATE_REQUIRED, MoveRefused, Output, PostInvalid, PostRefused
from scripts.ci_lab.delivery import CLASSES
from scripts.ci_lab.head_index import HEADS
from scripts.ci_lab.pass_times import step
from scripts.github_app import GitAuthRefused

if TYPE_CHECKING:
    from scripts.ci_lab.scheduler import Scheduler, State

__all__ = ["cancel"]


def _shown(state: State, check: str) -> tuple[str, bool]:
    """Return the gate and shadow flag a grade posts one of its checks with."""
    from scripts.ci_lab import scheduler as s

    gate = GATE_REQUIRED if check == s.REQUIRED and state.posts_gate else check
    return gate, check not in state.authoritative


def _fed(engine: Scheduler, state: State, gone: Collection[str]) -> set[tuple[str, bool]]:
    """Return the checks the live grades of the head that stay feed in the same repository."""
    from scripts.ci_lab import scheduler as s

    others = engine.client.smembers(HEADS + state.head) - {state.run, *gone}
    grades = [grade for run in sorted(others) if (grade := engine.grade(run)) is not None and grade.repo == state.repo]
    return {_shown(grade, check) for grade in grades for check in (*grade.gates, *grade.idle, s.REQUIRED)}


@step("cancel checks")
def cancel(engine: Scheduler, run: str, reason: str, gone: Collection[str] = ()) -> list[str]:
    """Complete each check run a retired grade left open as cancelled, saying why, and name each refused post. `gone`
    holds the runs retired beside it. Each post is tried once and none stops the retirement: the first check is ended
    alone, only an answer of invalid lets the others be tried after its refusal, and those are ended together,
    `OLD_GRADE_CLOSES` at a time."""
    from scripts.ci_lab import scheduler as s

    state = engine.grade(run)
    if state is None:
        return []
    still = [check for check, (status, _) in state.posted.items() if status != "completed" and check in state.runs]
    fed = _fed(engine, state, gone) if still else set[tuple[str, bool]]()
    left = [check for check in still if _shown(state, check) not in fed]
    if not left:
        return []
    title, page = f"{CLASSES[state.tier]} grade retired", f"{state.repo}/commit/{state.head}"
    output = Output(title, f"The lab ended this grade without a verdict: {reason}", (), run, state.grader, page)

    def end(check: str) -> Exception | None:
        gate, shadow = _shown(state, check)
        try:
            poster = engine.ports.checks(s.repository_slug(state.repo))
            poster.seed(state.head, gate, run, state.runs[check], str(state.posted[check][0]), shadow)
            poster.post(state.head, gate, "completed", "cancelled", output, shadow)
        except (GitAuthRefused, PostRefused, MoveRefused, OSError) as error:
            return error
        return None

    ended = [end(left[0])]
    if ended[0] is None or isinstance(ended[0], PostInvalid):
        with ThreadPoolExecutor(max_workers=s.OLD_GRADE_CLOSES) as pool:
            ended += pool.map(end, left[1:])
    return [
        f"cannot end {check} of {run} on {state.head}: {error}"
        for check, error in zip(left, ended, strict=False)
        if error is not None
    ]
