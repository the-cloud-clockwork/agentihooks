"""The required check of a dev head's lab grade reads no mutation gate, as GitHub's Gate — Required reads none."""

import pytest

from scripts.ci_lab import github_gate, scheduler
from scripts.ci_lab.grade_state import Flags, Slot, State
from scripts.ci_lab.outcomes import FAILED, PASSED
from scripts.ci_lab.units import Priority

pytestmark = pytest.mark.unit

DEV_TIERS = (Priority.PROMOTION, Priority.BACKFILL)
PULL_TIERS = (Priority.HOTFIX, Priority.PULL_REQUEST)
GATES = {"lint": "static", "mutation-stats": "stats", "mutation": "mutant"}
GREEN = dict.fromkeys(GATES.values(), PASSED)
UNFLAGGED = Flags()


def grade(tier: Priority, outcomes: dict[str, str], flags: Flags = UNFLAGGED) -> State:
    """A stored grade of one static unit, one statistics unit and one mutant unit with the given outcomes."""
    frame = list(scheduler._frame_required(tier, "none"))
    state = State("run", "https://github.com/org/repo", "a" * 40, "b" * 40, int(tier), "dev", "t", "g", flags, {}, [])
    state.required = frame
    state.outputs["select"] = {"scope": "none"}
    state.gates = {**{job: [] for job in frame}, **{gate: [kind] for gate, kind in GATES.items()}}
    state.units = {
        kind: Slot(kind, kind, [kind], job=f"job:{kind}", outcome=outcomes.get(kind, ""), started=True)
        for kind in GATES.values()
    }
    return state


@pytest.mark.parametrize("tier", DEV_TIERS)
@pytest.mark.feature("lab-required-mutation-beside")
def test_a_dev_head_whose_only_red_units_are_mutation_units_has_a_green_required_check(tier: Priority) -> None:
    targets = scheduler._checks(grade(tier, {"static": PASSED, "stats": FAILED, "mutant": FAILED}))
    assert targets[scheduler.REQUIRED] == ("completed", "success")
    assert targets["mutation-stats"] == targets["mutation"] == ("completed", "failure")


@pytest.mark.parametrize("tier", DEV_TIERS)
@pytest.mark.feature("lab-required-mutation-beside")
def test_the_required_check_of_a_dev_head_does_not_wait_for_its_mutation_units(tier: Priority) -> None:
    targets = scheduler._checks(grade(tier, {"static": PASSED}))
    assert targets[scheduler.REQUIRED] == ("completed", "success")
    assert targets["mutation-stats"] == targets["mutation"] == ("in_progress", None)


@pytest.mark.parametrize("tier", DEV_TIERS)
@pytest.mark.feature("lab-required-mutation-beside")
def test_a_failed_unit_of_another_gate_still_turns_the_required_check_of_a_dev_head_red(tier: Priority) -> None:
    targets = scheduler._checks(grade(tier, {**GREEN, "static": FAILED}))
    assert targets[scheduler.REQUIRED] == ("completed", "failure")


@pytest.mark.parametrize("tier", PULL_TIERS)
@pytest.mark.feature("lab-required-mutation-beside")
def test_a_pull_request_grade_still_requires_its_mutation_gates(tier: Priority) -> None:
    flags = Flags(mutation="true")
    green = scheduler._checks(grade(tier, GREEN, flags))
    red = scheduler._checks(grade(tier, {**GREEN, "mutant": FAILED}, flags))
    running = scheduler._checks(grade(tier, {"static": PASSED, "stats": PASSED}, flags))
    assert green[scheduler.REQUIRED] == ("completed", "success")
    assert red[scheduler.REQUIRED] == ("completed", "failure")
    assert running[scheduler.REQUIRED] == ("in_progress", None)


@pytest.mark.feature("lab-required-mutation-beside")
def test_the_required_check_names_the_gates_that_stand_beside_it() -> None:
    beside = grade(Priority.PROMOTION, {})
    assert github_gate.beside(beside) == {"mutation", "mutation-stats"}
    assert github_gate.beside_line(beside) == (
        "\nBeside this check, each with a check and a colour of its own: mutation, mutation-stats."
        " Gate — Required neither needs nor reads them."
    )
    required = grade(Priority.PULL_REQUEST, {}, Flags(mutation="true"))
    assert github_gate.beside(required) == frozenset()
    assert github_gate.beside_line(required) == ""


@pytest.mark.feature("lab-required-mutation-beside")
def test_the_gate_the_lab_posts_on_a_promotion_head_says_that_mutation_is_not_graded_there() -> None:
    release = grade(Priority.PULL_REQUEST, {}, Flags(mutation="true"))
    assert github_gate.beside_line(release) == ""
    release.posts_gate = True
    assert github_gate.beside_line(release) == "\nMutation is not graded here, only in a run of its own."
