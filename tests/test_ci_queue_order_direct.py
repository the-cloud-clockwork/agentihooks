from copy import deepcopy
from typing import Any

import pytest

from scripts import ci_gate_queue

Jobs = dict[str, dict[str, Any]]
CONSUMERS = ("select", "collect", "test-count", "split", "unit")
CLAUSE = "(github.event_name != 'merge_group' || needs.queue-order.result == 'success') && "


@pytest.fixture
def direct_jobs() -> tuple[Jobs, Jobs]:
    original: Jobs = {
        name: {"needs": [f"before-{name}"], "if": f"${{{{ !cancelled() && keep_{name} }}}}"} for name in CONSUMERS
    }
    original["select"]["runs-on"] = "light"
    original["authority"] = {"name": "independent authority", "steps": [{"name": "queue-order label"}]}
    candidate = deepcopy(original)
    candidate["queue-order"] = {
        "if": "github.event_name == 'merge_group'",
        "runs-on": "light",
        "permissions": {"contents": "read"},
        "steps": [
            {"uses": "actions/checkout@v4", "with": {"ref": "${{ github.sha }}", "persist-credentials": False}},
            {"uses": "actions/setup-python@v5", "with": {"python-version": "3.12"}},
            {
                "name": "Mint the queue admission read token",
                "id": "app-token",
                "uses": "actions/create-github-app-token@v3.2.0",
                "with": {
                    "client-id": "${{ secrets.TCC_CI_CLIENT_ID }}",
                    "private-key": "${{ secrets.TCC_CI_APP_PRIVATE_KEY }}",
                    "repositories": "${{ github.event.repository.name }}",
                    "permission-actions": "read",
                    "permission-contents": "read",
                },
            },
            {
                "name": "Admit queue runners after predecessor shard allocation",
                "env": {"GH_TOKEN": "${{ steps.app-token.outputs.token }}"},
                "run": "python -m scripts.ci_queue_order",
            },
        ],
    }
    for name in CONSUMERS:
        candidate[name]["needs"].append("queue-order")
        candidate[name]["if"] = f"${{{{ !cancelled() && {CLAUSE}keep_{name} }}}}"
    return original, candidate


@pytest.mark.feature("queue-head-admission-protected")
def test_direct_admission_restores_every_consumer_and_preserves_unrelated_jobs(direct_jobs: tuple[Jobs, Jobs]) -> None:
    original, candidate = direct_jobs
    ci_gate_queue._ordered(candidate)
    assert candidate == original


@pytest.mark.parametrize("consumer", CONSUMERS)
@pytest.mark.feature("queue-head-admission-protected")
def test_direct_admission_preserves_every_retained_dependency(direct_jobs: tuple[Jobs, Jobs], consumer: str) -> None:
    original, candidate = direct_jobs
    original[consumer]["needs"] = ["before-first", "before-second"]
    candidate[consumer]["needs"] = ["before-first", "before-second", "queue-order"]
    ci_gate_queue._ordered(candidate)
    assert candidate == original


@pytest.mark.feature("queue-head-admission-protected")
def test_direct_absent_admission_leaves_an_unreferenced_graph_unchanged(direct_jobs: tuple[Jobs, Jobs]) -> None:
    original, _ = direct_jobs
    before = deepcopy(original)
    ci_gate_queue._ordered(original)
    assert original == before


@pytest.mark.parametrize("consumer", CONSUMERS)
@pytest.mark.feature("queue-head-admission-protected")
def test_direct_absent_admission_preserves_a_graph_with_a_missing_consumer(
    direct_jobs: tuple[Jobs, Jobs], consumer: str
) -> None:
    original, _ = direct_jobs
    del original[consumer]
    before = deepcopy(original)
    ci_gate_queue._ordered(original)
    assert original == before


@pytest.mark.parametrize("consumer", CONSUMERS)
@pytest.mark.parametrize("reference", ("needs", "if"))
@pytest.mark.feature("queue-head-admission-protected")
def test_direct_absent_admission_rejects_each_independent_reference(
    direct_jobs: tuple[Jobs, Jobs], consumer: str, reference: str
) -> None:
    original, _ = direct_jobs
    if reference == "needs":
        original[consumer]["needs"].append("queue-order")
    else:
        original[consumer]["if"] = "needs.queue-order.result == 'success'"
    with pytest.raises(ValueError):
        ci_gate_queue._ordered(original)


@pytest.mark.parametrize("consumer", CONSUMERS)
@pytest.mark.parametrize("needs", (None, "queue-order", [], ["queue-order", "after"], ["queue-order", "queue-order"]))
@pytest.mark.feature("queue-head-admission-protected")
def test_direct_admission_requires_one_final_dependency_in_each_consumer(
    direct_jobs: tuple[Jobs, Jobs], consumer: str, needs: Any
) -> None:
    _, candidate = direct_jobs
    candidate[consumer]["needs"] = needs
    with pytest.raises(ValueError):
        ci_gate_queue._ordered(candidate)


@pytest.mark.parametrize("consumer", CONSUMERS)
@pytest.mark.feature("queue-head-admission-protected")
def test_direct_admission_rejects_each_missing_consumer_as_a_workflow_error(
    direct_jobs: tuple[Jobs, Jobs], consumer: str
) -> None:
    _, candidate = direct_jobs
    del candidate[consumer]
    with pytest.raises(ValueError):
        ci_gate_queue._ordered(candidate)


@pytest.mark.parametrize("consumer", CONSUMERS)
@pytest.mark.parametrize(
    "condition",
    (
        None,
        False,
        "${{ !cancelled() && keep }}",
        "${{ !cancelled() && needs.queue-order.result == 'success' && keep }}",
        f"${{{{ {CLAUSE}keep }}}}",
        f"${{{{ !cancelled() && {CLAUSE}needs.queue-order.result == 'success' }}}}",
    ),
)
@pytest.mark.feature("queue-head-admission-protected")
def test_direct_admission_requires_the_exact_single_success_guard(
    direct_jobs: tuple[Jobs, Jobs], consumer: str, condition: Any
) -> None:
    _, candidate = direct_jobs
    candidate[consumer]["if"] = condition
    with pytest.raises(ValueError):
        ci_gate_queue._ordered(candidate)


@pytest.mark.parametrize(
    ("step", "field", "replacement"),
    (
        (0, "uses", "actions/checkout@v3"),
        (0, "with", {"ref": "untrusted", "persist-credentials": False}),
        (0, "with", {"ref": "${{ github.sha }}", "persist-credentials": True}),
        (1, "with", {"python-version": "3.13"}),
        (2, "id", "other-token"),
        (2, "uses", "actions/create-github-app-token@v3"),
        (2, "with", {"permission-actions": "write", "permission-contents": "read"}),
        (3, "env", {"GH_TOKEN": "${{ github.token }}"}),
        (3, "run", "python -m scripts.other"),
    ),
)
@pytest.mark.feature("queue-head-admission-protected")
def test_direct_admission_rejects_an_altered_job_before_normalizing(
    direct_jobs: tuple[Jobs, Jobs], step: int, field: str, replacement: Any
) -> None:
    _, candidate = direct_jobs
    candidate["queue-order"]["steps"][step][field] = replacement
    with pytest.raises(ValueError):
        ci_gate_queue._ordered(candidate)


@pytest.mark.feature("queue-head-admission-protected")
def test_direct_normalization_rejects_admission_without_dynamic_contexts(direct_jobs: tuple[Jobs, Jobs]) -> None:
    _, candidate = direct_jobs
    workflows = {"test.yml": {"jobs": candidate}}
    before = deepcopy(workflows)
    with pytest.raises(ValueError):
        ci_gate_queue.normalize(workflows)
    assert workflows == before


@pytest.mark.feature("queue-head-admission-protected")
def test_direct_normalization_copies_the_reviewed_pair_and_restores_only_admission(
    direct_jobs: tuple[Jobs, Jobs],
) -> None:
    original, candidate = direct_jobs
    inventory = ci_gate_queue.REQUIRED | ci_gate_queue.SKIPPED | {"unit", "unit-lost", "unit-rerun", "queue-fail-fast"}
    additions = {
        "gate-required": {"name": ci_gate_queue.SUMMARY_NAME, "runs-on": "light", "needs": sorted(inventory)},
        "queue-fail-fast": ci_gate_queue.watcher("light"),
        "reuse": {"if": "github.event_name != 'merge_group' && github.event_name != 'pull_request'"},
    }
    candidate.update(deepcopy(additions))
    original.update(deepcopy(additions))
    original["gate-required"]["name"] = "Gate — Required"
    original["queue-fail-fast"]["name"] = "queue-fail-fast"
    workflows = {"test.yml": {"jobs": candidate}}
    before = deepcopy(workflows)
    assert ci_gate_queue.normalize(workflows) == {"test.yml": {"jobs": original}}
    assert workflows == before
