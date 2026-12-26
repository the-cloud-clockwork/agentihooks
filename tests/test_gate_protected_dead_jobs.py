"""The protected grader lets the jobs and the workflow nothing can start leave, and nothing that still grades."""

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from scripts import ci_reuse, ci_wiring, gate_protected

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
FILE = "test.yml"
OLD = "equivalence.yml"
INVENTORY = "The early queue gate must preserve the reviewed graded inventory"
Tree = tuple[dict[str, Any], dict[str, Any]]


def _tree() -> Tree:
    """Return this repository's workflows and wiring."""
    return copy.deepcopy(ci_wiring.load(ROOT)), json.loads((ROOT / ci_wiring.CONFIG).read_text())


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
        gate["steps"] = [*gate["steps"][:-1], *ci_reuse.sonar_preparation(gate["steps"][-1:], reverse=True)]
    replaced = {f"{FILE}/{name}" for name in gone}
    config["lab_gates"] = {name: row for name, row in config["lab_gates"].items() if row["replaces"] not in replaced}
    return workflows, config


def _graded(head: Tree) -> list[str]:
    actors = json.loads((ROOT / ".github/workflows/trusted-actors.json").read_text())
    return gate_protected.grade(*_tree(), *head, actors)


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
def test_the_output_only_the_selected_tests_read_stays_while_that_job_does() -> None:
    workflows, config = _tree()
    workflows[FILE]["jobs"]["select"]["outputs"].pop("key")
    assert _graded((workflows, config)) == ["The head changes the durations provenance context outputs."]
