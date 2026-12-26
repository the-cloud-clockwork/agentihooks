"""A gate run of dev grades with the promoted graders, so a head whose own grader passes its fault is still refused."""

import sys
from pathlib import Path
from typing import Any

import pytest

from tests.test_ci_grader_gates import (
    BASE_CHECKOUT,
    FOR_LOOP,
    GRADER_CHECKOUT,
    _git,
    _run,
    _run_step,
    _steps,
)

pytestmark = pytest.mark.unit

LINT = "scripts/ci_for_substitution.py"
MUTATION = "scripts/ci_mutation/regrade.py"
MUTATION_CHECKOUT = "Check out the protected mutation grader"
REFUSES = 'print("the promoted copy refuses")\nraise SystemExit(1)\n'
PASSES = 'print("the head copy passes itself")\nraise SystemExit(0)\n'
SHARD_GRADE = "Grade the shard report from the protected grader"
GRADES = [
    ("test.yml", "lint", (BASE_CHECKOUT, GRADER_CHECKOUT), FOR_LOOP),
    ("proofs.yml", "mutation-plan", (MUTATION_CHECKOUT,), "Hold the planned mutation bases to the protected grader"),
    ("proofs.yml", "gate-mutation-stats", (MUTATION_CHECKOUT,), SHARD_GRADE),
    ("proofs.yml", "mutation-shard", (MUTATION_CHECKOUT,), SHARD_GRADE),
]


def _graders(repo: Path, source: str) -> str:
    """Commit the source as the lint and the mutation grader and return the commit."""
    for name in (LINT, MUTATION):
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        (path.parent / "__init__.py").write_text("")
        path.write_text(source)
    _git(repo, "add", "scripts")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "graders")
    return _git(repo, "rev-parse", "HEAD")


def _gate_head(tmp_path: Path) -> tuple[Path, str, str]:
    """Return a checkout of a dev head whose graders pass everything, with the promoted revision before it."""
    origin, repo = tmp_path / "origin.git", tmp_path / "repo"
    _git(tmp_path, "init", "-q", "--bare", "-b", "dev", str(origin))
    _git(origin, "config", "uploadpack.allowAnySHA1InWant", "true")
    _git(tmp_path, "init", "-q", "-b", "dev", str(repo))
    _git(repo, "remote", "add", "origin", str(origin))
    promoted, head = _graders(repo, REFUSES), _graders(repo, PASSES)
    _git(repo, "push", "-q", "origin", "dev")
    return repo, promoted, head


def _dispatch(base: str) -> dict[str, Any]:
    return {"event_name": "workflow_dispatch", "ref": "refs/heads/dev", "event": {}, "inputs": {"base": base}}


@pytest.mark.feature("gate-run-graders-come-from-the-promoted-revision")
@pytest.mark.parametrize(
    "workflow,job,checkouts,grade", GRADES, ids=[job.removeprefix("gate-") for _, job, _, _ in GRADES]
)
def test_a_gate_head_whose_grader_passes_itself_is_refused_by_the_promoted_copy(
    tmp_path: Path, workflow: str, job: str, checkouts: tuple[str, ...], grade: str
) -> None:
    repo, promoted, head = _gate_head(tmp_path)
    steps = _steps(workflow, job)
    results: dict[str, tuple[int, str]] = {}
    for base in (promoted, head):
        runner = tmp_path / f"runner-{base}"
        (runner / "bin").mkdir(parents=True)
        (runner / "bin/python").symlink_to(sys.executable)
        for name in checkouts:
            _run_step(steps[name], repo, runner, _dispatch(base))
        assert _git(runner / "grader", "rev-parse", "HEAD") == base
        done = _run(f"export BASE={base} BASES={base}\n{steps[grade]['run']}", repo, runner)
        results[base] = (done.returncode, done.stdout.strip())
    assert results[promoted] == (1, "the promoted copy refuses")
    assert results[head] == (0, "the head copy passes itself")
