from typing import Any

import pytest

from scripts.swarm import claim_hold, phase_state, slice_check, thin_task

SPEC = (
    "Teach the claim path to admit fully specified work while its phase is still being planned. "
    "The function phase_state.admits returns True for a build ready task in a planning phase and keeps every "
    "other task held until the phase builds. Keep the planner route for tasks without a full spec. "
    "Done when tests prove a build ready task is claimable while its phase plans."
)
AREAS = [f"scripts/swarm/area{n}.py" for n in range(slice_check.Limits().max_areas + 1)]


def task(**fields: Any) -> dict[str, Any]:
    return {
        "id": "ready",
        "phase": "p",
        "lane": "eng",
        "kind": "code",
        "state": "open",
        "description": SPEC,
        "territory": ["scripts/swarm/phase_state.py"],
        **fields,
    }


def doc(phase: dict[str, Any], *tasks: dict[str, Any]) -> dict[str, Any]:
    return {"phases": [{"id": "first"}, phase], "tasks": list(tasks)}


def plan(state: str) -> dict[str, Any]:
    return {"id": "plan-p", "phase": "p", "kind": "plan", "lane": "plan", "state": state}


PHASES = {
    "to_plan": ({"id": "p", "planning": "auto"}, ()),
    "planning": ({"id": "p", "planning": "auto"}, (plan("open"),)),
    "in_review": ({"id": "p", "planning": "auto"}, (plan("done"),)),
}


@pytest.mark.parametrize("state", sorted(PHASES))
@pytest.mark.feature("swarm-build-ready")
def test_a_build_ready_task_in_a_phase_being_planned_is_admitted_and_never_marked_thin(state: str) -> None:
    phase, plans = PHASES[state]
    ready = task()
    document = doc(phase, ready, *plans)
    assert phase_state.lifecycle(phase, document) == state
    assert thin_task.build_ready(ready)
    assert phase_state.admits(ready, document)
    assert claim_hold.phased(ready, document) == ""
    assert thin_task.exempt(ready)
    assert thin_task.thin(ready) == []


@pytest.mark.feature("swarm-build-ready")
def test_a_build_ready_task_still_waits_for_an_earlier_phase() -> None:
    phase = {"id": "p", "planning": "auto", "depends_on": ["first"]}
    ready = task()
    document = doc(phase, ready)
    assert thin_task.build_ready(ready)
    assert phase_state.lifecycle(phase, document) == "waiting"
    assert not phase_state.admits(ready, document)


@pytest.mark.feature("swarm-build-ready")
def test_a_build_ready_task_is_not_graded_by_the_area_limit() -> None:
    wide = task(territory=AREAS)
    phase = {"id": "p", "planning": "auto"}
    document = doc(phase, wide, {**plan("done"), "proof": {"slice": "ready"}})
    assert thin_task.build_ready(wide)
    assert slice_check.task_problems(wide, document, slice_check.Limits()) == []
    assert slice_check.check(phase, document, slice_check.Limits()) == []


@pytest.mark.parametrize("state", ["planning", "in_review"])
@pytest.mark.feature("swarm-build-ready")
def test_a_planner_written_build_ready_task_waits_for_the_slice_review(state: str) -> None:
    phase, plans = PHASES[state]
    sliced = task(plan_slice="ready-slice")
    assert thin_task.build_ready(sliced)
    assert not phase_state.admits(sliced, doc(phase, sliced, *plans))
    assert claim_hold.phased(sliced, doc(phase, sliced, *plans))
    standalone = task()
    assert phase_state.admits(standalone, doc(phase, standalone, *plans))


@pytest.mark.feature("swarm-build-ready")
def test_a_build_ready_task_in_the_plan_lane_is_still_reported() -> None:
    misplaced = task(lane="plan", territory=AREAS)
    phase = {"id": "p", "planning": "auto"}
    document = doc(phase, misplaced, {**plan("done"), "proof": {"slice": "ready"}})
    assert thin_task.build_ready(misplaced)
    assert slice_check.task_problems(misplaced, document, slice_check.Limits()) == ["Task ready is in the plan lane."]


@pytest.mark.parametrize(
    "fields",
    [
        {"description": "Fix the queue."},
        {"description": SPEC.replace("Done when", "Later")},
        {"territory": []},
        {"description": SPEC.replace("phase_state.admits returns True", "admission accepts it")},
    ],
)
@pytest.mark.feature("swarm-build-ready")
def test_a_task_that_is_not_build_ready_still_goes_to_the_planner(fields: dict[str, Any]) -> None:
    thin = task(**fields)
    phase, plans = PHASES["planning"]
    document = doc(phase, thin, *plans)
    assert not thin_task.build_ready(thin)
    assert not phase_state.admits(thin, document)
    assert claim_hold.phased(thin, document)
    assert not thin_task.exempt(thin)
