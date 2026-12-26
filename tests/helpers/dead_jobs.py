"""Puts the retired unit-selected and sonar-prepare jobs back into an in-memory tree for graders still proven against them."""

import copy
from typing import Any

from scripts import ci_reuse

FILE = "test.yml"
OLD_FILE = "equivalence.yml"
UNIT_SELECTED = "unit-selected"
SONAR_PREPARE = "sonar-prepare"
SELECT_KEY = "${{ steps.stored.outputs.cache-matched-key }}"

UNIT_SELECTED_JOB: dict[str, Any] = {
    "if": (
        "${{ !cancelled() && github.event_name == 'pull_request' && needs.select.result == 'success' "
        "&& needs.select.outputs.scope == 'selected' && fromJSON(needs.lab-authority.outputs.authoritative "
        "|| '{}')['unit-selected'] != true }}"
    ),
    "needs": ["select", "lab-authority"],
}
SONAR_PREPARE_JOB: dict[str, Any] = {
    "if": (
        "${{ !cancelled() && github.event_name == 'pull_request' "
        "&& github.event.pull_request.head.repo.full_name == github.repository && needs.select.result == 'success' "
        "&& needs.select.outputs.scope != 'none' && needs.select.outputs.sonar != 'skip' "
        "&& fromJSON(needs.lab-verdict.outputs.authoritative || '{}')['sonar'] != true }}"
    ),
    "needs": ["select", "lab-verdict", "collect"],
}
LAB_GATE_ROW: dict[str, str] = {
    "reason": (
        "The lab grades on every pushed head what the Actions unit-selected job grades; while delivery.yaml "
        "lab.authoritative lists unit-selected, Gate Required reads this check run in place of that job."
    ),
    "owner": "eng-11@rig-grade-swarm",
    "replaces": f"{FILE}/{UNIT_SELECTED}",
}
OLD_WORKFLOW: dict[str, Any] = {
    "on": {
        "pull_request": {
            "branches": ["dev"],
            "paths": ["scripts/swarm_ledger/**", "tests/swarm_ledger/**", f".github/workflows/{OLD_FILE}"],
        }
    },
    "jobs": {"ledger-equivalence": {"runs-on": "ubuntu-latest"}},
}
OLD_OUTSIDE_ROW: dict[str, str] = {
    "reason": (
        "Replays ledger storage and pages on every pull request that touches the ledger package, its tests or this "
        "workflow; the equivalence gate task wires it into the gate."
    ),
    "owner": "ci-1@rig-grade-swarm",
}
_NEEDED_AFTER: dict[str, tuple[tuple[str, str], ...]] = {
    "gate-required": ((UNIT_SELECTED, "unit-rerun"), (SONAR_PREPARE, "sonar")),
    "stage-budget": ((UNIT_SELECTED, "unit-rerun"), (SONAR_PREPARE, "sonar")),
    "sonar": ((UNIT_SELECTED, "unit"), (SONAR_PREPARE, UNIT_SELECTED)),
    "test-summary": ((UNIT_SELECTED, "unit"),),
}


def _insert_after(needs: list[str], name: str, after: str) -> None:
    if name not in needs:
        needs.insert(needs.index(after) + 1, name)


def with_select_key(workflows: dict[str, Any]) -> dict[str, Any]:
    """Return the tree with the select job's dropped durations cache key output back."""
    workflows = copy.deepcopy(workflows)
    workflows[FILE]["jobs"]["select"]["outputs"]["key"] = SELECT_KEY
    return workflows


def with_dead_jobs(workflows: dict[str, Any], config: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return the tree with the select output, the two jobs, their needs and their lab row back."""
    workflows = with_select_key(workflows)
    config = copy.deepcopy(config)
    jobs = workflows[FILE]["jobs"]
    jobs[UNIT_SELECTED] = copy.deepcopy(UNIT_SELECTED_JOB)
    jobs[SONAR_PREPARE] = copy.deepcopy(SONAR_PREPARE_JOB)
    for job_id, placements in _NEEDED_AFTER.items():
        needs = jobs[job_id]["needs"]
        for name, after in placements:
            _insert_after(needs, name, after)
    gate = jobs["gate-required"]
    restored: Any = ci_reuse.sonar_preparation(gate["steps"][-1:])
    gate["steps"] = [*gate["steps"][:-1], *restored]
    config.setdefault("lab_gates", {})[f"lab/{UNIT_SELECTED}"] = LAB_GATE_ROW
    return workflows, config


def with_old_equivalence(workflows: dict[str, Any], config: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return the tree with the removed ledger equivalence workflow and its outside-the-gate row back."""
    workflows = copy.deepcopy(workflows)
    config = copy.deepcopy(config)
    workflows[OLD_FILE] = copy.deepcopy(OLD_WORKFLOW)
    config.setdefault("outside_gate", {})[f"{OLD_FILE}/ledger-equivalence"] = OLD_OUTSIDE_ROW
    return workflows, config
