import copy
from functools import lru_cache
from pathlib import Path
from types import ModuleType
from typing import Any

from scripts import ci_frozen

ROOT = Path(__file__).resolve().parents[1]
CANDIDATE = "0a858be41c40af2b7d15ce98636e849c208489f8"
CURRENT_NEEDS = "${{ steps.current-lab-verdict.outputs.needs || toJSON(needs) }}"
LEGACY_NEEDS = "${{ toJSON(needs) }}"


@lru_cache(maxsize=1)
def candidate_grader() -> ModuleType:
    path = ROOT / ci_frozen.CANDIDATES / CANDIDATE
    module = ModuleType("scripts.constrained_refresh_candidate")
    module.__file__ = str(path)
    exec(compile(path.read_bytes(), str(path), "exec"), module.__dict__)
    return module


def legacy_gate_steps(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    aggregate = next(step for step in steps if step.get("name") == "Require every gate to succeed")
    if len(steps) == 1:
        assert aggregate["env"]["NEEDS"] == LEGACY_NEEDS
    else:
        assert steps[:-1] == candidate_grader()._lab_refresh_steps()
        assert steps[-1] == aggregate
        assert aggregate["env"]["NEEDS"] == CURRENT_NEEDS
    return [{**aggregate, "env": {**aggregate["env"], "NEEDS": LEGACY_NEEDS}}]


def legacy_gate_workflow(workflow: dict[Any, Any]) -> dict[Any, Any]:
    workflow = copy.deepcopy(workflow)
    job = workflow["jobs"]["gate-required"]
    job["steps"] = legacy_gate_steps(job["steps"])
    return workflow


def legacy_gate_workflows(workflows: dict[str, dict[Any, Any]]) -> dict[str, dict[Any, Any]]:
    return {**workflows, "test.yml": legacy_gate_workflow(workflows["test.yml"])}
