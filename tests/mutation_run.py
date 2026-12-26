"""The one mutation run: the eight mutation jobs of the Proofs workflow under the names the tests know them by."""

from pathlib import Path
from typing import Any

from tests.helpers.workflow_yaml import load_yaml

PROOFS = Path(__file__).resolve().parents[1] / ".github/workflows/proofs.yml"
TAKEN = {"mutation": "gate-mutation", "mutation-stats": "gate-mutation-stats"}
JOBS = (
    "mutation-stats-seed",
    "mutation-plan",
    "mutation-stats",
    "mutation-refine",
    "mutation-probe",
    "mutation-replan",
    "mutation-shard",
    "mutation",
)


def renamed(node: Any) -> Any:
    """Return a copy of the node in which every expression reads the jobs under the names of the tests."""
    if isinstance(node, dict):
        return {key: renamed(value) for key, value in node.items()}
    if isinstance(node, list):
        return [renamed(value) for value in node]
    return node.replace("needs.gate-mutation", "needs.mutation") if isinstance(node, str) else node


def needed(job: dict[str, Any]) -> list[str]:
    """Return the needs of a job as a list, in their order and under the names of the tests."""
    names = {given: name for name, given in TAKEN.items()}
    needs = job.get("needs", [])
    return [names.get(need, need) for need in ([needs] if isinstance(needs, str) else needs)]


def workflow() -> dict[str, Any]:
    """Return the Proofs workflow with only the jobs of the mutation run."""
    whole = load_yaml(PROOFS)
    held = {name: whole["jobs"][TAKEN.get(name, name)] for name in JOBS}
    return {**whole, "jobs": {name: {**renamed(job), "needs": needed(job)} for name, job in held.items()}}


def jobs() -> dict[str, Any]:
    """Return the jobs of the mutation run."""
    return workflow()["jobs"]
