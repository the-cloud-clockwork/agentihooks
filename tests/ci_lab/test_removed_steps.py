"""A gate grade leaves out a base step whose step and script the graded commit removed, and names it in the check text."""

import json
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest
import yaml

from scripts.ci_lab import scheduler
from scripts.ci_lab.digests import Toolchain
from scripts.ci_lab.intake import GradeRequest
from scripts.ci_lab.units import Priority
from scripts.dep_manifest import _git
from tests.ci_lab.test_scheduler import ACTOR, HEAD_A, Run, _commit, _no_tests, _unknown, pull_plan, unit
from tests.ci_lab.test_scheduler import lab as lab
from tests.ci_lab.test_scheduler import origin as origin

WORKFLOW = ".github/workflows/test.yml"
KEPT = {"name": "Kept check", "run": "python tests/kept.py"}
OLD = {"name": "Old check", "run": "python tests/old.py"}
SCAN = {"name": "Own scan", "run": "semgrep scan --error src"}
PACKAGED = {"name": "Packaged check", "run": "python -m packaged_tool src"}
SCRIPTS = {"tests/kept.py": "kept = 1\n", "tests/old.py": "old = 1\n"}
LEFT_OUT = "semgrep/old-check"


def _workflow(*steps: dict[str, str]) -> str:
    return yaml.safe_dump({"jobs": {"semgrep": {"steps": list(steps)}}})


def _grade(
    tmp_path: Path,
    repo: Path,
    head_steps: tuple[dict[str, str], ...],
    removed: tuple[str, ...],
    *,
    gate: bool = True,
    promotion: bool = False,
    extra: dict[str, str] | None = None,
) -> scheduler.Plan:
    base = _commit(repo, {WORKFLOW: _workflow(KEPT, OLD, SCAN, PACKAGED), **SCRIPTS})
    for path in removed:
        _git(repo, "rm", "-q", path)
    head = _commit(repo, {WORKFLOW: _workflow(*head_steps), "src/a.py": "a = 9\n", **(extra or {})})
    node = tmp_path / "node"
    _git(tmp_path, "init", "-q", "--bare", str(node))
    toolchain = Toolchain("3.12", {}, "", "", "image", {})
    expander = scheduler.MirrorExpander(node, tmp_path / "mirrors" / "stores", toolchain, _no_tests, _unknown)
    request = GradeRequest(f"file://{repo}", head, base, Priority.PULL_REQUEST, ACTOR, False)
    return expander.expand(replace(request, gate=gate, promotion=head if promotion else ""))


def _steps(plan: scheduler.Plan) -> set[str]:
    return {name for item in plan.gates["semgrep"] for name in item.members if not name.endswith("@head")}


ALL = {"semgrep/kept-check", LEFT_OUT, "semgrep/own-scan", "semgrep/packaged-check"}


@pytest.mark.feature("lab-gate-leaves-out-removed-steps")
@pytest.mark.parametrize(("gate", "promotion"), [(True, False), (False, True)])
def test_a_gate_and_a_release_leave_out_a_step_whose_step_and_script_the_graded_commit_removed(
    tmp_path: Path, origin: tuple[Path, str, str], gate: bool, promotion: bool
) -> None:
    found = _grade(tmp_path, origin[0], (KEPT, SCAN, PACKAGED), ("tests/old.py",), gate=gate, promotion=promotion)
    assert _steps(found) == ALL - {LEFT_OUT}
    assert found.left_out == (LEFT_OUT,)


@pytest.mark.feature("lab-gate-leaves-out-removed-steps")
def test_an_ordinary_pull_request_keeps_every_step_of_its_base(tmp_path: Path, origin: tuple[Path, str, str]) -> None:
    found = _grade(tmp_path, origin[0], (KEPT, SCAN, PACKAGED), ("tests/old.py",), gate=False)
    assert _steps(found) == ALL
    assert found.left_out == ()


RENAMED = {"name": "Renamed check", "run": "python tests/old.py"}
REUSED = {"name": "Old check", "run": "python tests/kept.py --old"}
EMPTIED = {"name": "Old check", "run": "echo ok"}
ACTION = {"name": "Old check", "uses": "actions/checkout@v4"}
NUMBERED = {"id": "second", "name": "Old check", "run": "echo ok"}


@pytest.mark.feature("lab-gate-leaves-out-removed-steps")
@pytest.mark.parametrize(
    ("steps", "removed", "extra"),
    [
        pytest.param((KEPT, OLD, SCAN, PACKAGED), ("tests/old.py",), {}, id="script-gone-step-stays"),
        pytest.param((KEPT, REUSED, SCAN, PACKAGED), ("tests/old.py",), {}, id="script-gone-step-runs-another"),
        pytest.param((KEPT, RENAMED, SCAN, PACKAGED), ("tests/old.py",), {}, id="script-gone-renamed-step-runs-it"),
        pytest.param((KEPT, EMPTIED, SCAN, PACKAGED), ("tests/old.py",), {}, id="script-gone-step-emptied"),
        pytest.param((KEPT, ACTION, SCAN, PACKAGED), ("tests/old.py",), {}, id="script-gone-step-uses-an-action"),
        pytest.param((KEPT, NUMBERED, SCAN, PACKAGED), ("tests/old.py",), {}, id="script-gone-step-gained-an-id"),
        pytest.param(
            (KEPT, SCAN, PACKAGED),
            ("tests/old.py",),
            {".github/workflows/other.yml": json.dumps({"jobs": {"other": {"steps": [EMPTIED]}}})},
            id="script-gone-step-moved-and-emptied",
        ),
        pytest.param((KEPT, SCAN, PACKAGED), (), {}, id="step-gone-script-stays"),
        pytest.param(
            (KEPT, SCAN, PACKAGED),
            ("tests/old.py",),
            {".github/workflows/other.yml": json.dumps({"jobs": {"other": {"steps": [OLD]}}})},
            id="another-workflow-still-runs-it",
        ),
        pytest.param((KEPT, OLD), (), {}, id="steps-gone-that-run-no-script-of-the-repository"),
    ],
)
def test_a_gate_keeps_a_step_unless_the_graded_commit_removed_both_it_and_its_script(
    tmp_path: Path,
    origin: tuple[Path, str, str],
    steps: tuple[dict[str, str], ...],
    removed: tuple[str, ...],
    extra: dict[str, str],
) -> None:
    found = _grade(tmp_path, origin[0], steps, removed, extra=extra)
    assert _steps(found) == ALL
    assert found.left_out == ()


@pytest.mark.feature("lab-gate-leaves-out-removed-steps")
@pytest.mark.parametrize("text", ["jobs: {other: []}", "jobs: {other: {steps: [text]}}", "2026-12-25: {}"])
def test_a_gate_refuses_a_commit_whose_workflows_cannot_be_read(
    tmp_path: Path, origin: tuple[Path, str, str], text: str
) -> None:
    with pytest.raises(ValueError, match="cannot read the workflows of the graded commit"):
        _grade(tmp_path, origin[0], (KEPT, SCAN, PACKAGED), (), extra={".github/workflows/other.yml": text})


@pytest.mark.feature("lab-gate-leaves-out-removed-steps")
def test_the_check_text_of_the_job_and_of_the_whole_grade_names_each_step_left_out(lab: Callable[..., Run]) -> None:
    planned = pull_plan({"lint": (unit(1),), "semgrep": (unit(2),)})
    run = lab({HEAD_A: replace(planned, left_out=(LEFT_OUT,))})
    run.push(HEAD_A, event="pull_request", action="synchronize")
    run.tick(1000)
    named = {
        gate: f"The graded commit removed these steps of its base with their scripts, so the lab left them out: {LEFT_OUT}."
        in output.summary
        for _, gate, _, _, output, _ in run.lab.poster.posts
        if gate in ("lint", "semgrep", scheduler.REQUIRED)
    }
    assert named == {"lint": False, "semgrep": True, scheduler.REQUIRED: True}
    assert run.grade(HEAD_A).left_out == [LEFT_OUT]
