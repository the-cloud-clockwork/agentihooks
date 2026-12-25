"""The protected grader admits the declared non gate job that cancels a pull request run after a failed clean baseline."""

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from scripts import ci_runner_trust, ci_wiring, gate_protected
from tests.test_gate_protected import _POLICY, _aggregators
from tests.test_gate_protected_beside import _beside, _required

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


def _pair(needs: list[str], unplanned: tuple[str, ...] = ()) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return a base and a head holding both mutation producers, the head adding the cancel job with the given needs.

    A producer named in ``unplanned`` runs only on pushes and is no Gate Required need; the others are.
    """
    base, head = _aggregators()
    for workflow in (base, head):
        for producer in ("mutation-plan", "mutation-stats"):
            workflow["jobs"][producer] = {"runs-on": "ubuntu-latest"}
            if producer in unplanned:
                workflow["jobs"][producer]["if"] = "github.event_name == 'push'"
            else:
                workflow["jobs"]["gate-required"]["needs"].append(producer)
    head["jobs"][CANCEL] = {**copy.deepcopy(CONSUMER), "needs": needs}
    return base, head


def _graded(base: dict[str, Any], head: dict[str, Any], key: str = DECLARED) -> list[str]:
    """Return the protected problems of the head that declares only the given job key as a non gate."""
    config: ci_wiring.Wiring = {"not_gates": {key: DECLARATION}}
    return gate_protected.grade({"test.yml": base}, {}, {"test.yml": head}, config, _POLICY)


@pytest.mark.feature("protected-grader-baseline-cancel-non-gate")
@pytest.mark.parametrize(
    "needs", [["mutation-plan"], ["mutation-plan", "mutation-stats"], ["mutation-stats", "mutation-plan"]]
)
def test_the_consumer_cancel_job_declared_only_in_the_head_grades_clean(needs: list[str]) -> None:
    base, head = _pair(needs)
    assert _graded(base, head) == []


@pytest.mark.feature("protected-grader-baseline-cancel-non-gate")
@pytest.mark.parametrize("job", ["mutation-baseline-cancels", "baseline-cancel", "mutation-plan-cancel", "audit"])
def test_any_other_job_declared_only_in_the_head_stays_refused(job: str) -> None:
    base, head = _pair(["mutation-plan"])
    head["jobs"][job] = head["jobs"].pop(CANCEL)
    assert _graded(base, head, f"test.yml/{job}") == [UNWIRED.format(f"test.yml/{job}")]


@pytest.mark.feature("protected-grader-baseline-cancel-non-gate")
@pytest.mark.parametrize(
    "needs",
    [
        [],
        ["unit"],
        ["lint"],
        ["mutation-stats"],
        ["mutation-plan", "unit"],
        ["mutation-plan", "mutation-stats", "unit"],
    ],
)
def test_the_cancel_job_needing_other_producers_stays_refused(needs: list[str]) -> None:
    base, head = _pair(needs)
    assert _graded(base, head) == [UNWIRED.format(DECLARED)]


@pytest.mark.feature("protected-grader-baseline-cancel-non-gate")
@pytest.mark.parametrize(
    ("needs", "unplanned"),
    [
        (["mutation-plan"], ("mutation-plan",)),
        (["mutation-plan", "mutation-stats"], ("mutation-stats",)),
        (["mutation-plan", "mutation-stats"], ("mutation-plan",)),
    ],
)
def test_the_cancel_job_stays_refused_while_a_producer_is_no_gate_need(
    needs: list[str], unplanned: tuple[str, ...]
) -> None:
    base, head = _pair(needs, unplanned)
    assert _graded(base, head) == [UNWIRED.format(DECLARED)]


@pytest.mark.feature("protected-grader-baseline-cancel-non-gate")
def test_the_cancel_job_stays_refused_without_its_own_declaration() -> None:
    base, head = _pair(["mutation-plan"])
    problems = gate_protected.grade({"test.yml": base}, {}, {"test.yml": head}, {}, _POLICY)
    assert problems == [UNWIRED.format(DECLARED)]


@pytest.mark.feature("protected-grader-baseline-cancel-non-gate")
def test_the_admission_reads_only_the_cancel_job_needs_never_its_body() -> None:
    base, head = _pair(["mutation-plan"])
    head["jobs"][CANCEL] |= {
        "if": "${{ always() }}",
        "permissions": {"contents": "write", "actions": "write"},
        "steps": [{"name": "Any other step", "run": "echo any other body"}],
    }
    assert _graded(base, head) == []


@pytest.mark.feature("protected-grader-baseline-cancel-non-gate")
@pytest.mark.parametrize(
    ("needs", "expected"),
    [
        (["mutation-plan"], []),
        (["mutation-plan", "mutation-stats"], []),
        (["mutation-stats"], [UNWIRED.format(DECLARED)]),
        (["mutation-plan", "mutation-stats", "unit"], [UNWIRED.format(DECLARED)]),
    ],
)
def test_the_repository_admits_only_the_reviewed_cancel_job_declared_in_the_head(
    needs: list[str], expected: list[str]
) -> None:
    base, config = _required()
    assert _repository_graded(base, config, needs) == expected


@pytest.mark.feature("protected-grader-baseline-cancel-non-gate")
def test_a_gate_without_the_mutation_jobs_admits_no_cancel_job() -> None:
    base, config = _beside()
    assert _repository_graded(base, config, ["mutation-plan"]) == [UNWIRED.format(DECLARED)]


def _repository_graded(base: dict[str, Any], config: Any, needs: list[str]) -> list[str]:
    """Return the protected problems of the repository's workflows once the head adds the declared cancel job."""
    actors: Any = json.loads((ROOT / ci_runner_trust.ACTORS).read_text())
    head = copy.deepcopy(base)
    head["test.yml"]["jobs"][CANCEL] = {**copy.deepcopy(CONSUMER), "needs": needs}
    base_config = copy.deepcopy(config)
    base_config["not_gates"].pop(DECLARED, None)
    head_config = copy.deepcopy(base_config)
    head_config["not_gates"][DECLARED] = DECLARATION
    return gate_protected.grade(base, base_config, head, head_config, actors)
