"""The protected grader accepts a Gate Required without the mutation jobs, and no weaker form of it."""

import copy
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from scripts import ci_runner_trust, ci_wiring, gate_protected

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
FILE = "test.yml"
BESIDE = ("mutation-plan", "mutation-stats", "mutation")
INVENTORY = "The early queue gate must preserve the reviewed graded inventory"
STEPS = "The head's Gate — Required changes its steps; the protected branch grades with its own."
Tree = tuple[dict[str, Any], dict[str, Any]]


def _required() -> Tree:
    """Return this repository's workflows and wiring, whose Gate Required needs the mutation jobs."""
    return ci_wiring.load(ROOT), json.loads((ROOT / ci_wiring.CONFIG).read_text())


def _beside() -> Tree:
    """Return them with the mutation jobs declared outside Gate Required, which no longer reads them."""
    workflows, config = copy.deepcopy(_required())
    gate = _gate(workflows)
    gate["needs"] = [name for name in gate["needs"] if name not in BESIDE]
    gate["steps"][-1]["env"]["MUTATION"] = "false"
    del gate["steps"][-1]["env"]["INLINE"]
    for name in BESIDE:
        config["not_gates"][f"{FILE}/{name}"] = {"reason": "worked off beside a release", "owner": "ci-1@swarm"}
    return workflows, config


def _gate(workflows: dict[str, Any]) -> dict[str, Any]:
    return workflows[FILE]["jobs"]["gate-required"]


def _graded(base: Tree, head: Tree) -> list[str]:
    actors: Any = json.loads((ROOT / ci_runner_trust.ACTORS).read_text())
    base_config: Any = base[1]
    head_config: Any = head[1]
    return gate_protected.grade(base[0], base_config, head[0], head_config, actors)


@pytest.mark.feature("protected-grader-mutation-beside")
def test_the_gate_may_drop_the_mutation_jobs_together_and_take_them_back() -> None:
    assert _graded(_required(), _required()) == []
    assert _graded(_required(), _beside()) == []
    assert _graded(_beside(), _beside()) == []
    assert _graded(_beside(), _required()) == []


@pytest.mark.feature("protected-grader-mutation-beside")
def test_a_gate_that_still_needs_the_mutation_jobs_may_not_stop_reading_them() -> None:
    head = _beside()
    _gate(head[0])["needs"] += BESIDE
    assert STEPS in _graded(_required(), head)


def _keep_plan(head: Tree) -> None:
    _gate(head[0])["needs"].append("mutation-plan")


def _keep_merge(head: Tree) -> None:
    _gate(head[0])["needs"].append("mutation")


def _drop_lint(head: Tree) -> None:
    _gate(head[0])["needs"].remove("lint")


def _pin_kind(head: Tree) -> None:
    _gate(head[0])["steps"][-1]["env"]["KIND"] = "false"


def _accept_all(head: Tree) -> None:
    _gate(head[0])["steps"][-1]["run"] = "exit 0"


@pytest.mark.feature("protected-grader-mutation-beside")
@pytest.mark.parametrize(
    ("weaken", "refused"),
    [
        (_keep_plan, INVENTORY),
        (_keep_merge, INVENTORY),
        (_drop_lint, INVENTORY),
        (_pin_kind, STEPS),
        (_accept_all, STEPS),
    ],
)
def test_a_weaker_gate_beside_the_mutation_jobs_stays_refused(weaken: Callable[[Tree], None], refused: str) -> None:
    head = _beside()
    weaken(head)
    assert _graded(_required(), head) == [refused]


@pytest.mark.feature("protected-grader-mutation-beside")
def test_each_mutation_job_beside_the_gate_needs_its_declaration() -> None:
    for name in BESIDE:
        head = _beside()
        del head[1]["not_gates"][f"{FILE}/{name}"]
        refused = f"{FILE}/{name} runs on pull requests but is not a need of Gate — Required."
        assert _graded(_required(), head) == [refused]


@pytest.mark.feature("protected-grader-mutation-beside")
def test_no_other_job_leaves_the_gate_by_a_declaration_of_the_head() -> None:
    head = _beside()
    head[0][FILE]["jobs"]["audit"] = {"runs-on": "ubuntu-latest"}
    head[1]["not_gates"][f"{FILE}/audit"] = {"reason": "why", "owner": "ci-1@swarm"}
    refused = f"{FILE}/audit runs on pull requests but is not a need of Gate — Required."
    assert _graded(_required(), head) == [refused]
