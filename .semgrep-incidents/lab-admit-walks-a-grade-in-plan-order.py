from collections.abc import Callable, Iterable
from typing import Any

from scripts.ci_lab.units import Unit


def admits_the_units_of_a_grade_in_plan_order(state: Any, admits: Callable[[int], bool]) -> list[Unit]:
    admitted: list[Unit] = []
    for slot in state.units.values():
        if slot.held and admits(state.tier):
            slot.held = False
            # ruleid: lab-admit-walks-a-grade-in-plan-order
            admitted.append(Unit(slot.kind, slot.key, tuple(slot.members)))
    return admitted


def admits_the_units_of_a_grade_by_their_refs_in_plan_order(state: Any, admits: Callable[[int], bool]) -> list[Unit]:
    admitted: list[Unit] = []
    for _, slot in state.units.items():
        if slot.held and admits(state.tier):
            slot.held = False
            # ruleid: lab-admit-walks-a-grade-in-plan-order
            admitted.append(Unit(slot.kind, slot.key, tuple(slot.members), manifest_digest=slot.manifest_digest))
    return admitted


def admits_the_units_of_a_grade_in_an_order_of_its_own(state: Any, admits: Callable[[int], bool]) -> list[Unit]:
    admitted: list[Unit] = []
    for slot in sorted(state.units.values(), key=lambda slot: slot.key):
        if slot.held and admits(state.tier):
            slot.held = False
            # ruleid: lab-admit-walks-a-grade-in-plan-order
            admitted.append(Unit(slot.kind, slot.key, tuple(slot.members)))
    return admitted


def _solo_first(slots: Iterable[Any]) -> list[Any]:
    return sorted(slots, key=lambda slot: not slot.solo)


def admits_the_solo_units_of_a_grade_first(state: Any, admits: Callable[[int], bool]) -> list[Unit]:
    admitted: list[Unit] = []
    for slot in _solo_first(state.units.values()):
        if slot.held and admits(state.tier):
            slot.held = False
            # ok: lab-admit-walks-a-grade-in-plan-order
            admitted.append(Unit(slot.kind, slot.key, tuple(slot.members), manifest_digest=slot.manifest_digest))
    return admitted


def admits_the_units_of_a_grade_sorted_again_after_the_solo_first_step(
    state: Any, admits: Callable[[int], bool]
) -> list[Unit]:
    admitted: list[Unit] = []
    for slot in sorted(_solo_first(state.units.values()), key=lambda slot: slot.key):
        if slot.held and admits(state.tier):
            slot.held = False
            # ruleid: lab-admit-walks-a-grade-in-plan-order
            admitted.append(Unit(slot.kind, slot.key, tuple(slot.members)))
    return admitted


def admits_the_solo_units_of_a_grade_first_and_counts_them(state: Any, admits: Callable[[int], bool]) -> list[Unit]:
    admitted: list[Unit] = []
    for _, slot in enumerate(_solo_first(state.units.values())):
        if slot.held and admits(state.tier):
            slot.held = False
            # ok: lab-admit-walks-a-grade-in-plan-order
            admitted.append(Unit(slot.kind, slot.key, tuple(slot.members)))
    return admitted


def drops_the_held_units_of_a_grade_in_plan_order(state: Any) -> list[str]:
    dropped: list[str] = []
    for slot in state.units.values():
        if slot.held:
            # ok: lab-admit-walks-a-grade-in-plan-order
            slot.held = False
            dropped.append(slot.key)
    return dropped
