"""Live check that the lab's required check names and counts each gate job the lab did not grade, and that the lab
decides no release while the gate needs such a job, over a workflow and a delivery.yaml held in memory."""

from typing import Any, cast
from unittest.mock import Mock

GATE: dict[str, Any] = {"needs": ["lint", "sonar"]}
TESTS: dict[str, Any] = {"test.yml": {"jobs": {"lint": {}, "sonar": {}, "promote": {}, "gate-required": GATE}}}


def _shown() -> tuple[str, str]:
    """The title and the summary of the required check of a grade that ran lint alone."""
    from scripts.ci_lab import release_gate, scheduler
    from scripts.ci_lab.grade_state import Flags, State

    state = State(
        run="run",
        repo="repo",
        head="head",
        base="base",
        tier=1,
        lane="lane",
        tree="tree",
        grader="base",
        flags=Flags(),
        outputs={},
        skipped=[],
        superseded=True,
        ungraded=release_gate.ungraded(TESTS, {"lint": ["unit"], "sonar": []}),
    )
    output = cast(Any, scheduler.Scheduler)._output(Mock(), state, scheduler.REQUIRED, "in_progress")
    return output.title, output.summary


def _decides(left: dict[str, str]) -> bool:
    """Whether the lab decides a release that lists lint alone and leaves these jobs to GitHub's own run."""
    import io
    import json
    from contextlib import redirect_stdout
    from dataclasses import replace

    from scripts.ci_lab import release_gate
    from scripts.ci_lab.intake import GradeRequest
    from scripts.ci_lab.units import Priority

    mutation: dict[str, Any] = {"run_on": "ready", "mutants_per_changed_line": "all", "arid": []}
    lab: dict[str, Any] = {"authoritative": ["lint"], "mutation": mutation, "check_prefix": "lab"}
    delivered = json.dumps({"lab": {**lab, "gate_required": True, "left_to_gate_run": left}})
    request = GradeRequest("repo", "head", "base", Priority.PULL_REQUEST, "actor", False)

    def git(*command: str) -> str:
        if command[0] == "ls-tree":
            return "delivery.yaml\n"
        return delivered if command[0] == "show" else "tree\ntree\n"

    with redirect_stdout(io.StringIO()):
        return release_gate.flagged(replace(request, promotion="graded"), Mock(), git, ["lint"], lambda: [TESTS])


def named() -> bool:
    """Whether the required check counts and names the ungraded job the gate needs and names the other one, and the lab
    decides a release only once that needed job is left to GitHub's own run with a reason."""
    title, summary = _shown()
    told = "needs them (1): sonar." in summary and "other jobs (1): promote." in summary
    counted = title.endswith("needed jobs not graded: 1")
    return told and counted and not _decides({}) and _decides({"sonar": "the promotion waits for that run"})
