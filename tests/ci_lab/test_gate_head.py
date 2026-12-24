import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts.ci_lab import checks, scheduler, webhooks
from scripts.ci_lab.units import Priority
from scripts.ci_lab.webhooks import CheckEvent, HeadEvent
from scripts.dep_manifest import _git
from tests.ci_lab.test_promotion_gate import APP, Engine, Origin
from tests.ci_lab.test_promotion_gate import engine as engine
from tests.ci_lab.test_scheduler import DELIVERY, HEAD_A, _commit
from tests.ci_lab.test_scheduler import origin as origin

REPO = "https://github.com/acme/widgets"
LISTED = json.dumps({"lab": {**DELIVERY["lab"], "authoritative": ["lint"]}})
ROOT = Path(__file__).resolve().parents[2]


def completed(**changes: Any) -> dict[str, Any]:
    run = {
        "name": "lab-authority",
        "head_sha": HEAD_A,
        "conclusion": "success",
        "app": {"slug": "github-actions"},
        "output": {"summary": None},
        "check_suite": {"head_branch": "dev"},
        **changes,
    }
    return {
        "action": "completed",
        "repository": {"html_url": REPO},
        "sender": {"login": APP},
        "check_run": run,
    }


def gate(repo: Path, head: str, actor: str = APP) -> scheduler.Head:
    return scheduler.Head(HeadEvent(webhooks.GATE, f"file://{repo}", head, "", actor, "completed"), head)


def promote(repo: Path, message: str) -> None:
    """Point main at a commit with the message, as a promotion leaves it."""
    main = _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit-tree", "dev^{tree}", "-m", message)
    _git(repo, "update-ref", "refs/heads/main", main.strip())


def released(repo: Path) -> tuple[str, str]:
    """Return the promoted revision main names and a dev head two pushes after it."""
    promoted = _commit(repo, {"delivery.yaml": LISTED})
    promote(repo, f"Promote green dev to main (#1)\n\nGraded dev revision: {promoted}\n\nTests: link")
    _commit(repo, {"src/a.py": "a = 3\n"})
    return promoted, _commit(repo, {"src/a.py": "a = 4\n"})


@pytest.mark.feature("lab-gate-head-grade")
def test_the_passed_authority_check_of_a_gate_run_is_a_gate_head_beside_its_check_event() -> None:
    check, head = webhooks.head_events("check_run", completed())
    assert isinstance(check, CheckEvent)
    assert head == HeadEvent("gate", REPO, HEAD_A, "", APP, "completed")


@pytest.mark.feature("lab-gate-head-grade")
@pytest.mark.parametrize(
    "changes",
    [
        {"name": "lab-verdict"},
        {"conclusion": "cancelled"},
        {"app": {"slug": "another-app"}},
        {"check_suite": {"head_branch": "feature"}},
    ],
    ids=["another-job", "not-passed", "another-app", "another-branch"],
)
def test_any_other_completed_check_asks_for_no_gate_grade(changes: dict[str, Any]) -> None:
    [event] = webhooks.head_events("check_run", completed(**changes))
    assert isinstance(event, CheckEvent)


@pytest.mark.feature("lab-gate-head-grade")
def test_the_authority_job_runs_on_a_gate_run_of_dev_under_the_name_the_lab_reads() -> None:
    job = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"][webhooks.GATE_JOB]
    assert "name" not in job
    assert "github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/dev'" in job["if"]


@pytest.mark.feature("lab-gate-head-grade")
def test_a_gate_head_grades_against_the_promoted_revision_under_the_authoritative_names(
    engine: Engine, origin: Origin
) -> None:
    repo = origin[0]
    promoted, head = released(repo)
    lab, inbox = engine.start()
    inbox.pending.append(gate(repo, head))
    lab.tick(1000)
    [run] = engine.runs()
    grade = lab.grade(run)
    assert grade is not None
    assert (grade.head, grade.base, grade.grader) == (head, promoted, promoted)
    assert (grade.tier, grade.gates["mutation"]) == (Priority.PULL_REQUEST, [])
    names = {checks.name(name, shadow) for _, name, _, _, _, shadow in engine.poster.posts}
    assert {"lab/lint", "lab-shadow/required"} <= names
    summaries = {output.summary for _, name, _, _, output, _ in engine.poster.posts if name == "lint"}
    assert summaries == {f"1 units of lint on {head} against {promoted}"}


@pytest.mark.feature("lab-gate-head-grade")
def test_a_scheduler_restarted_in_the_quiet_window_builds_the_same_gate_grade(engine: Engine, origin: Origin) -> None:
    repo = origin[0]
    promoted, head = released(repo)
    engine.quiet_ms = 500
    lab, inbox = engine.start()
    inbox.pending.append(gate(repo, head))
    lab.tick(1000)
    assert engine.runs() == []
    again, _ = engine.start()
    again.tick(2000)
    [run] = engine.runs()
    grade = again.grade(run)
    assert grade is not None
    assert (grade.base, grade.gates["mutation"]) == (promoted, [])


@pytest.mark.feature("lab-gate-head-grade")
def test_a_restart_keeps_a_gate_grade_whose_head_is_no_open_pull_request(engine: Engine, origin: Origin) -> None:
    repo = origin[0]
    _, head = released(repo)
    lab, inbox = engine.start()
    inbox.pending.append(gate(repo, head))
    lab.tick(1000)
    [run] = engine.runs()
    again, _ = engine.start()

    def nothing_wanted(repo: str) -> frozenset[str]:
        return frozenset()

    again.ports = replace(again.ports, wanted=nothing_wanted)
    again.tick(2000)
    assert run in engine.client.smembers(scheduler.LIVE)


@pytest.mark.feature("lab-gate-head-grade")
def test_a_head_dev_does_not_reach_and_the_promoted_revision_get_no_gate_grade(engine: Engine, origin: Origin) -> None:
    repo = origin[0]
    promoted, head = released(repo)
    _git(repo, "checkout", "-q", "-b", "feature")
    stray = _commit(repo, {"src/a.py": "a = 5\n"})
    _git(repo, "checkout", "-q", "dev")
    lab, inbox = engine.start()
    inbox.pending += [gate(repo, stray), gate(repo, promoted), gate(repo, head, "stranger")]
    actions = lab.tick(1000)
    refused = "cannot resolve the promoted base of gate head {0}: {0} is no dev head after the promoted revision {1}"
    assert {refused.format(sha, promoted) for sha in (stray, promoted)} <= set(actions)
    assert f"untrusted stranger head {head}" in actions
    assert engine.runs() == []


@pytest.mark.feature("lab-gate-head-grade")
def test_a_main_that_names_no_graded_revision_or_is_missing_grades_no_gate_head(engine: Engine, origin: Origin) -> None:
    repo = origin[0]
    _, head = released(repo)
    promote(repo, "Some other commit")
    lab, inbox = engine.start()
    inbox.pending.append(gate(repo, head))
    refused = f"cannot resolve the promoted base of gate head {head}: "
    assert f"{refused}main names no graded dev revision" in lab.tick(1000)
    _git(repo, "update-ref", "-d", "refs/heads/main")
    inbox.pending.append(gate(repo, head))
    assert [line for line in lab.tick(2000) if line.startswith(f"{refused}Command ")]
    assert engine.runs() == []
