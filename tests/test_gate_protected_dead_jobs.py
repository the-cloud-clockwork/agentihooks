"""The protected grader lets the jobs and the workflow nothing can start leave, and nothing that still grades."""

import json
from pathlib import Path
from typing import Any

import pytest

from scripts import ci_reuse, ci_runner_trust, ci_wiring, gate_protected
from tests.helpers import dead_jobs

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
FILE = "test.yml"
OLD = "equivalence.yml"
INVENTORY = "The early queue gate must preserve the reviewed graded inventory"
SUMMARY = "The test summary must use the reviewed reporting job."
Tree = tuple[dict[str, Any], dict[str, Any]]


def _tree() -> Tree:
    """Return this repository's workflows and wiring, with the two dead jobs and the old workflow put back."""
    workflows, config = dead_jobs.with_dead_jobs(
        ci_wiring.load(ROOT), json.loads((ROOT / ci_wiring.CONFIG).read_text())
    )
    return dead_jobs.with_old_equivalence(workflows, config)


def _without(*gone: str) -> Tree:
    """Return them without the named jobs of the Tests workflow, their needs and their lab rows."""
    workflows, config = _tree()
    jobs = workflows[FILE]["jobs"]
    for name in gone:
        jobs.pop(name)
        for job in jobs.values():
            if isinstance(job.get("needs"), list):
                job["needs"] = [need for need in job["needs"] if need != name]
    if "sonar-prepare" in gone:
        gate = jobs["gate-required"]
        summing: Any = ci_reuse.sonar_preparation(gate["steps"][-1:], reverse=True)
        gate["steps"] = [*gate["steps"][:-1], *summing]
    replaced = {f"{FILE}/{name}" for name in gone}
    config["lab_gates"] = {name: row for name, row in config["lab_gates"].items() if row["replaces"] not in replaced}
    return workflows, config


def _graded(head: Tree) -> list[str]:
    base = _tree()
    actors: Any = json.loads((ROOT / ci_runner_trust.ACTORS).read_text())
    base_config: Any = base[1]
    head_config: Any = head[1]
    return gate_protected.grade(base[0], base_config, head[0], head_config, actors)


@pytest.mark.feature("protected-grader-lets-dead-jobs-leave")
def test_the_dead_jobs_and_the_old_equivalence_workflow_may_leave_together() -> None:
    workflows, config = _without("unit-selected", "sonar-prepare")
    workflows[FILE]["jobs"]["select"]["outputs"].pop("key")
    workflows.pop(OLD)
    config["outside_gate"].pop(f"{OLD}/ledger-equivalence")
    assert _graded((workflows, config)) == []


@pytest.mark.feature("protected-grader-lets-dead-jobs-leave")
@pytest.mark.parametrize("gone", [("unit",), ("unit", "unit-selected"), ("unit-selected", "semgrep")])
def test_a_job_that_still_grades_may_not_leave_with_them(gone: tuple[str, ...]) -> None:
    assert INVENTORY in _graded(_without(*gone))


@pytest.mark.feature("protected-grader-lets-dead-jobs-leave")
def test_a_dead_job_that_stays_keeps_its_place_in_the_gate() -> None:
    workflows, config = _tree()
    workflows[FILE]["jobs"]["gate-required"]["needs"].remove("unit-selected")
    assert "The head's Gate — Required drops the base need unit-selected." in _graded((workflows, config))


@pytest.mark.feature("protected-grader-lets-dead-jobs-leave")
@pytest.mark.parametrize("needs", [[], ["unit-selected"], ["unit", "unit-selected"]])
def test_the_test_summary_still_waits_for_the_test_shards_alone(needs: list[str]) -> None:
    workflows, config = _without("unit-selected")
    summary = workflows[FILE]["jobs"]["test-summary"]
    assert summary["needs"] == ["unit"]
    assert SUMMARY not in _graded((workflows, config))
    summary["needs"] = needs
    assert SUMMARY in _graded((workflows, config))


@pytest.mark.feature("protected-grader-lets-dead-jobs-leave")
def test_the_output_only_the_selected_tests_read_stays_while_that_job_does() -> None:
    workflows, config = _tree()
    workflows[FILE]["jobs"]["select"]["outputs"].pop("key")
    assert _graded((workflows, config)) == ["The head changes the durations provenance context outputs."]
