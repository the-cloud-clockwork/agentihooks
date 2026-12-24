"""The planner's spawn prompt for a phase plan task, byte for byte against its golden file."""

from pathlib import Path
from typing import Any

import pytest

from scripts.swarm import prompt

GOLDEN = Path(__file__).with_name("phase_plan_prompt.golden")
PLANNER = "planner@abcdef-0001"
PHASE_PLAN: dict[str, Any] = {
    "id": "plan-one",
    "title": "Slice phase",
    "description": "Slice the login phase into pull request sized tasks.",
    "phase": "p1",
    "lane": "plan",
    "kind": "plan",
    "workspace": "/home/worker/.agentihooks/swarm/demo/tasks/plan-one",
}


def render() -> str:
    """Return the phase plan prompt the golden file holds; a deliberate prompt change rewrites the golden from it."""
    return prompt.build("demo", "/repo", "plan", PLANNER, PHASE_PLAN)


@pytest.mark.feature("phase-plan-prompt-golden")
def test_phase_plan_prompt_matches_its_golden_byte_for_byte() -> None:
    assert render() == GOLDEN.read_text(encoding="utf-8")
