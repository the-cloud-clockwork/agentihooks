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
MUTATION_ONLY = {"mutation-stats": "stats", "mutation": "mutant"}
SHARED = {"lint": "shared", "mutation": "shared"}
GREEN = dict.fromkeys(GATES.values(), PASSED)
UNFLAGGED = Flags()


def grade(tier: Priority, outcomes: dict[str, str], flags: Flags = UNFLAGGED, gates: dict[str, str] = GATES) -> State:
    """A stored grade of one unit for each named gate, a unit two gates name held once, with the given outcomes."""
    frame = [] if tier >= Priority.PROMOTION else [*scheduler.PULL_REQUIRED, *scheduler.PULL_MUTATION]
    state = State("run", "https://github.com/org/repo", "a" * 40, "b" * 40, int(tier), "dev", "t", "g", flags, {}, [])
    state.required = frame
    state.outputs["select"] = {"scope": "none"}
    state.gates = {**{job: [] for job in frame}, **{gate: [kind] for gate, kind in gates.items()}}
    state.units = {
        kind: Slot(kind, kind, [kind], job=f"job:{kind}", outcome=outcomes.get(kind, ""), started=True)
        for kind in dict.fromkeys(gates.values())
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


@pytest.mark.parametrize("tier", DEV_TIERS)
@pytest.mark.feature("lab-required-mutation-beside")
def test_a_dev_head_graded_by_mutation_units_alone_has_a_green_required_check_while_they_run(tier: Priority) -> None:
    targets = scheduler._checks(grade(tier, {}, gates=MUTATION_ONLY))
    assert targets[scheduler.REQUIRED] == ("completed", "success")
    assert targets["mutation-stats"] == targets["mutation"] == ("in_progress", None)


@pytest.mark.parametrize("tier", DEV_TIERS)
@pytest.mark.feature("lab-required-mutation-beside")
def test_a_dev_head_that_holds_no_unit_has_a_green_required_check_and_no_other(tier: Priority) -> None:
    assert scheduler._checks(grade(tier, {}, gates={})) == {scheduler.REQUIRED: ("completed", "success")}


@pytest.mark.parametrize("tier", PULL_TIERS)
@pytest.mark.feature("lab-required-mutation-beside")
def test_a_pull_request_graded_by_mutation_units_alone_waits_for_them(tier: Priority) -> None:
    targets = scheduler._checks(grade(tier, {}, Flags(mutation="true"), MUTATION_ONLY))
    assert targets[scheduler.REQUIRED] == ("in_progress", None)


@pytest.mark.parametrize("gates", [GATES, MUTATION_ONLY, {}])
@pytest.mark.parametrize("tier", DEV_TIERS)
@pytest.mark.feature("lab-required-mutation-beside")
def test_every_check_of_a_superseded_dev_grade_reads_cancelled(tier: Priority, gates: dict[str, str]) -> None:
    state = grade(tier, {"static": PASSED, "stats": FAILED}, gates=gates)
    state.superseded = True
    targets = scheduler._checks(state)
    assert targets.keys() == {scheduler.REQUIRED, *gates}
    assert set(targets.values()) == {("completed", "cancelled")}


@pytest.mark.parametrize("tier", DEV_TIERS)
@pytest.mark.feature("lab-required-mutation-beside")
def test_a_unit_a_mutation_gate_shares_with_a_deciding_gate_decides_the_required_check(tier: Priority) -> None:
    running = grade(tier, {}, gates=SHARED)
    assert github_gate.deciding(running) == ["shared"]
    assert scheduler._checks(running)[scheduler.REQUIRED] == ("in_progress", None)
    assert scheduler._checks(grade(tier, {"shared": FAILED}, gates=SHARED))[scheduler.REQUIRED] == (
        "completed",
        "failure",
    )
    assert scheduler._checks(grade(tier, {"shared": PASSED}, gates=SHARED))[scheduler.REQUIRED] == (
        "completed",
        "success",
    )


@pytest.mark.feature("lab-required-mutation-beside")
def test_the_required_check_names_a_mutation_gate_that_runs_no_unit_beside_it() -> None:
    state = grade(Priority.PROMOTION, {}, gates={"lint": "static", "mutation": "mutant"})
    state.idle = ["mutation-stats"]
    targets = scheduler._checks(state)
    assert targets["mutation-stats"] == ("completed", "skipped")
    assert targets[scheduler.REQUIRED] == ("in_progress", None)
    assert github_gate.beside(state) == {"mutation", "mutation-stats"}
    assert "of its own: mutation, mutation-stats." in github_gate.beside_line(state)


@pytest.mark.feature("lab-required-mutation-beside")
def test_the_line_beside_the_required_check_names_only_the_gates_that_have_a_check() -> None:
    state = grade(Priority.PROMOTION, {}, gates={"lint": "static", "mutation": "mutant"})
    state.gates["mutation-stats"] = []
    assert github_gate.beside(state) == {"mutation", "mutation-stats"}
    assert scheduler._checks(state).keys() == {scheduler.REQUIRED, "lint", "mutation"}
    assert "of its own: mutation. Gate" in github_gate.beside_line(state)
    state.gates["mutation"] = []
    assert github_gate.beside_line(state) == ""
    state.posts_gate = True
    assert github_gate.beside_line(state) == "\nMutation is not graded here, only in a run of its own."


@pytest.mark.parametrize("tier", DEV_TIERS)
@pytest.mark.feature("lab-required-mutation-beside")
def test_the_plan_of_a_dev_head_names_no_idle_gate(tier: Priority) -> None:
    plan = scheduler.frame(tier, "t", "g", {"lint": (), "mutation": (), "mutation-stats": ()}, ("lint", "unit"))
    assert plan.idle == frozenset()
    assert plan.gates.keys() == {"lint", "mutation", "mutation-stats"}


@pytest.mark.parametrize("tier", PULL_TIERS)
@pytest.mark.feature("lab-required-mutation-beside")
def test_an_idle_gate_of_a_superseded_pull_request_grade_keeps_its_skipped_check(tier: Priority) -> None:
    state = grade(tier, {"static": PASSED}, Flags(mutation="true"))
    state.idle = ["type-gate"]
    state.superseded = True
    targets = scheduler._checks(state)
    assert targets["type-gate"] == ("completed", "skipped")
    assert {targets[name] for name in (scheduler.REQUIRED, *GATES)} == {("completed", "cancelled")}
