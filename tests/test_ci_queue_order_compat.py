import copy
import json
from pathlib import Path
from typing import Any

import pytest

from scripts import ci_gate_queue, ci_runner_trust, ci_wiring, gate_protected

Workflows = dict[str, dict[str, Any]]
CONSUMERS = ("select", "collect", "test-count", "split", "unit")
CLAUSE = "(github.event_name != 'merge_group' || needs.queue-order.result == 'success') && "


@pytest.fixture
def reviewed() -> tuple[Workflows, Workflows, ci_wiring.Wiring, dict[str, Any]]:
    root = Path(__file__).resolve().parents[1]
    base = ci_wiring.load(root)
    base_jobs = base["test.yml"]["jobs"]
    if "queue-order" in base_jobs:
        base_jobs.pop("queue-order")
        for name in CONSUMERS:
            base_jobs[name]["needs"].remove("queue-order")
            base_jobs[name]["if"] = base_jobs[name]["if"].replace(CLAUSE, "", 1)
    candidate = copy.deepcopy(base)
    jobs = candidate["test.yml"]["jobs"]
    jobs["queue-order"] = {
        "if": "github.event_name == 'merge_group'",
        "runs-on": jobs["select"]["runs-on"],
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
        jobs[name]["needs"].append("queue-order")
        jobs[name]["if"] = jobs[name]["if"].replace("!cancelled() && ", f"!cancelled() && {CLAUSE}", 1)
    config = json.loads((root / ci_wiring.CONFIG).read_text())
    policy = json.loads((root / ci_runner_trust.ACTORS).read_text())
    return base, candidate, config, policy


@pytest.mark.feature("queue-head-admission-protected")
def test_the_reviewed_scheduling_form_preserves_all_protected_checks(
    reviewed: tuple[Workflows, Workflows, ci_wiring.Wiring, dict[str, Any]],
) -> None:
    base, candidate, config, policy = reviewed
    assert ci_wiring.check(candidate, config) == []
    assert gate_protected.grade(base, config, candidate, config, policy) == []


@pytest.mark.feature("queue-head-admission-protected")
def test_only_the_scheduling_additions_leave_the_normalized_graph(
    reviewed: tuple[Workflows, Workflows, ci_wiring.Wiring, dict[str, Any]],
) -> None:
    base, candidate, _, _ = reviewed
    before = copy.deepcopy(candidate)
    assert ci_gate_queue.normalize(candidate) == ci_gate_queue.normalize(base)
    assert candidate == before


@pytest.mark.feature("queue-head-admission-protected")
@pytest.mark.parametrize(
    "field,value",
    [
        ("if", "true"),
        ("runs-on", "unsafe"),
        ("permissions", {"contents": "write"}),
        ("steps", []),
        ("timeout-minutes", 1),
        ("needs", ["unit"]),
    ],
)
def test_an_unreviewed_scheduling_job_is_red(
    reviewed: tuple[Workflows, Workflows, ci_wiring.Wiring, dict[str, Any]],
    field: str,
    value: Any,
) -> None:
    base, candidate, config, policy = reviewed
    candidate["test.yml"]["jobs"]["queue-order"][field] = value
    assert ci_wiring.check(candidate, config)
    assert gate_protected.grade(base, config, candidate, config, policy)


@pytest.mark.feature("queue-head-admission-protected")
@pytest.mark.parametrize("consumer", CONSUMERS)
@pytest.mark.parametrize("field", ["needs", "if"])
def test_a_missing_runner_prerequisite_or_success_guard_is_red(
    reviewed: tuple[Workflows, Workflows, ci_wiring.Wiring, dict[str, Any]],
    consumer: str,
    field: str,
) -> None:
    base, candidate, config, policy = reviewed
    job = candidate["test.yml"]["jobs"][consumer]
    if field == "needs":
        job["needs"].remove("queue-order")
    else:
        job["if"] = job["if"].replace(CLAUSE, "", 1)
    assert ci_wiring.check(candidate, config)
    assert gate_protected.grade(base, config, candidate, config, policy)


@pytest.mark.feature("queue-head-admission-protected")
def test_admission_cannot_hide_a_weakened_required_inventory(
    reviewed: tuple[Workflows, Workflows, ci_wiring.Wiring, dict[str, Any]],
) -> None:
    base, candidate, config, policy = reviewed
    candidate["test.yml"]["jobs"]["gate-required"]["needs"].remove("unit")
    assert ci_wiring.check(candidate, config)
    assert gate_protected.grade(base, config, candidate, config, policy)


@pytest.mark.feature("queue-head-admission-protected")
def test_admission_cannot_hide_a_changed_queue_verifier(
    reviewed: tuple[Workflows, Workflows, ci_wiring.Wiring, dict[str, Any]],
) -> None:
    base, candidate, config, policy = reviewed
    candidate["test.yml"]["jobs"]["queue-fail-fast"]["steps"] = []
    assert ci_wiring.check(candidate, config)
    assert gate_protected.grade(base, config, candidate, config, policy)


@pytest.mark.feature("queue-head-admission-protected")
def test_unrelated_lab_authority_jobs_pass_through_unchanged(
    reviewed: tuple[Workflows, Workflows, ci_wiring.Wiring, dict[str, Any]],
) -> None:
    _, candidate, _, _ = reviewed
    authority = {"if": "github.event_name == 'merge_group'", "steps": [{"run": "read the exact reviewed authority"}]}
    candidate["test.yml"]["jobs"]["lab-authority"] = authority
    assert ci_gate_queue.normalize(candidate)["test.yml"]["jobs"]["lab-authority"] == authority


@pytest.mark.feature("queue-head-admission-protected")
def test_a_missing_admission_job_cannot_leave_live_prerequisites(
    reviewed: tuple[Workflows, Workflows, ci_wiring.Wiring, dict[str, Any]],
) -> None:
    base, candidate, config, policy = reviewed
    del candidate["test.yml"]["jobs"]["queue-order"]
    assert ci_wiring.check(candidate, config)
    assert gate_protected.grade(base, config, candidate, config, policy)


@pytest.mark.feature("queue-head-admission-protected")
@pytest.mark.parametrize("value", [None, "queue-order", ["queue-order", "queue-order"]])
def test_unreviewed_prerequisite_lists_stay_red(
    reviewed: tuple[Workflows, Workflows, ci_wiring.Wiring, dict[str, Any]],
    value: Any,
) -> None:
    base, candidate, config, policy = reviewed
    candidate["test.yml"]["jobs"]["select"]["needs"] = value
    assert ci_wiring.check(candidate, config)
    assert gate_protected.grade(base, config, candidate, config, policy)


@pytest.mark.feature("queue-head-admission-protected")
@pytest.mark.parametrize("value", [None, True, "${{ !cancelled() && needs.queue-order.result == 'success' }}"])
def test_only_the_exact_success_predicate_is_admitted(
    reviewed: tuple[Workflows, Workflows, ci_wiring.Wiring, dict[str, Any]],
    value: Any,
) -> None:
    base, candidate, config, policy = reviewed
    candidate["test.yml"]["jobs"]["select"]["if"] = value
    assert ci_wiring.check(candidate, config)
    assert gate_protected.grade(base, config, candidate, config, policy)


@pytest.mark.feature("queue-head-admission-protected")
def test_queue_admission_cannot_hide_outside_the_reviewed_context_pair(
    reviewed: tuple[Workflows, Workflows, ci_wiring.Wiring, dict[str, Any]],
) -> None:
    _, candidate, _, _ = reviewed
    jobs = candidate["test.yml"]["jobs"]
    jobs["gate-required"]["name"] = "Gate — Required"
    jobs["queue-fail-fast"]["name"] = "queue-fail-fast"
    with pytest.raises(ValueError, match="reviewed queue context pair"):
        ci_gate_queue.normalize(candidate)


@pytest.mark.feature("queue-head-admission-protected")
def test_an_unrelated_step_label_is_not_an_admission_prerequisite(
    reviewed: tuple[Workflows, Workflows, ci_wiring.Wiring, dict[str, Any]],
) -> None:
    base, _, _, _ = reviewed
    base["test.yml"]["jobs"]["select"]["steps"].append({"run": "echo queue-order"})
    assert ci_gate_queue.normalize(base)["test.yml"]["jobs"]["select"]["steps"][-1] == {"run": "echo queue-order"}


@pytest.mark.feature("queue-head-admission-protected")
@pytest.mark.parametrize("change", ["workflow-token", "actions-write", "job-actions"])
def test_admission_reads_use_only_the_existing_read_scoped_app_token(
    reviewed: tuple[Workflows, Workflows, ci_wiring.Wiring, dict[str, Any]],
    change: str,
) -> None:
    base, candidate, config, policy = reviewed
    job = candidate["test.yml"]["jobs"]["queue-order"]
    if change == "workflow-token":
        job["steps"][-1]["env"]["GH_TOKEN"] = "${{ github.token }}"
    elif change == "actions-write":
        job["steps"][-2]["with"]["permission-actions"] = "write"
    else:
        job["permissions"]["actions"] = "read"
    assert ci_wiring.check(candidate, config)
    assert gate_protected.grade(base, config, candidate, config, policy)
