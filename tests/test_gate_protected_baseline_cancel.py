"""The protected grader admits the declared non gate job that cancels a pull request run after a failed clean baseline."""

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from scripts import ci_runner_trust, ci_wiring, gate_protected
from tests.test_gate_protected import _POLICY, _aggregators

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
CANCEL = "mutation-baseline-cancel"
DECLARED = f"test.yml/{CANCEL}"
UNWIRED = "{} runs on pull requests but is not a need of Gate — Required."
CONSUMER: dict[str, Any] = {
    "if": (
        "${{ always() && github.event_name == 'pull_request' && needs.mutation-plan.result == 'failure' "
        "&& needs.mutation-plan.outputs.baseline_failed == 'true' }}"
    ),
    "needs": ["mutation-plan"],
    "permissions": {"contents": "read", "actions": "write"},
    "runs-on": "ubuntu-latest",
    "timeout-minutes": 1,
    "steps": [
        {
            "name": "Cancel remaining pull request jobs after Mutation clean baseline",
            "env": {"GH_TOKEN": "${{ github.token }}", "CHEAP_CHECK": "Mutation clean baseline"},
            "run": 'gh api --method POST "repos/$GITHUB_REPOSITORY/actions/runs/$GITHUB_RUN_ID/cancel"',
        }
    ],
}
DECLARATION = {
    "reason": "Operational cancellation after mutation planning has already failed with a definitive clean baseline.",
    "owner": "ci-1@rig-grade-swarm",
}


def _pair(needs: list[str], planned: bool = True) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return a base and a head holding the mutation plan job, the head adding the cancel job with the given needs."""
    base, head = _aggregators()
    for workflow in (base, head):
        workflow["jobs"]["mutation-plan"] = {"runs-on": "ubuntu-latest"}
        if planned:
            workflow["jobs"]["gate-required"]["needs"].append("mutation-plan")
        else:
            workflow["jobs"]["mutation-plan"]["if"] = "github.event_name == 'push'"
    head["jobs"][CANCEL] = {**copy.deepcopy(CONSUMER), "needs": needs}
    return base, head


def _graded(base: dict[str, Any], head: dict[str, Any], key: str = DECLARED) -> list[str]:
    """Return the protected problems of the head that declares only the given job key as a non gate."""
    config: ci_wiring.Wiring = {"not_gates": {key: DECLARATION}}
    return gate_protected.grade({"test.yml": base}, {}, {"test.yml": head}, config, _POLICY)


@pytest.mark.feature("protected-grader-baseline-cancel-non-gate")
def test_the_consumer_cancel_job_declared_only_in_the_head_grades_clean() -> None:
    base, head = _pair(["mutation-plan"])
    assert _graded(base, head) == []


@pytest.mark.feature("protected-grader-baseline-cancel-non-gate")
@pytest.mark.parametrize("job", ["mutation-baseline-cancels", "baseline-cancel", "mutation-plan-cancel", "audit"])
def test_any_other_job_declared_only_in_the_head_stays_refused(job: str) -> None:
    base, head = _pair(["mutation-plan"])
    head["jobs"][job] = head["jobs"].pop(CANCEL)
    assert _graded(base, head, f"test.yml/{job}") == [UNWIRED.format(f"test.yml/{job}")]


@pytest.mark.feature("protected-grader-baseline-cancel-non-gate")
@pytest.mark.parametrize("needs", [[], ["unit"], ["lint"], ["mutation-plan", "unit"]])
def test_the_cancel_job_needing_anything_but_the_mutation_plan_stays_refused(needs: list[str]) -> None:
    base, head = _pair(needs)
    assert _graded(base, head) == [UNWIRED.format(DECLARED)]


@pytest.mark.feature("protected-grader-baseline-cancel-non-gate")
def test_the_cancel_job_stays_refused_while_the_mutation_plan_is_no_gate_need() -> None:
    base, head = _pair(["mutation-plan"], planned=False)
    assert _graded(base, head) == [UNWIRED.format(DECLARED)]


@pytest.mark.feature("protected-grader-baseline-cancel-non-gate")
def test_the_cancel_job_stays_refused_without_its_own_declaration() -> None:
    base, head = _pair(["mutation-plan"])
    problems = gate_protected.grade({"test.yml": base}, {}, {"test.yml": head}, {}, _POLICY)
    assert problems == [UNWIRED.format(DECLARED)]


@pytest.mark.feature("protected-grader-baseline-cancel-non-gate")
@pytest.mark.parametrize(
    ("needs", "expected"),
    [(["mutation-plan"], []), (["mutation-plan", "mutation-stats"], [UNWIRED.format(DECLARED)])],
)
def test_the_repository_admits_only_the_reviewed_cancel_job_declared_in_the_head(
    needs: list[str], expected: list[str]
) -> None:
    base: dict[str, Any] = ci_wiring.load(ROOT)
    config: Any = json.loads((ROOT / ci_wiring.CONFIG).read_text())
    actors: Any = json.loads((ROOT / ci_runner_trust.ACTORS).read_text())
    head = copy.deepcopy(base)
    head["test.yml"]["jobs"][CANCEL] = {**copy.deepcopy(CONSUMER), "needs": needs}
    base_config = copy.deepcopy(config)
    base_config["not_gates"].pop(DECLARED, None)
    head_config = copy.deepcopy(base_config)
    head_config["not_gates"][DECLARED] = DECLARATION
    assert gate_protected.grade(base, base_config, head, head_config, actors) == expected
