from typing import Any

from scripts.ci_lab import github_gate

EVENTS = ("pull_request", "pull_request", "merge_group", "push", "workflow_dispatch")


def _target(state: Any, refs: list[str]) -> tuple[str, str | None]:
    return "completed", None


def _needs(state: Any) -> dict[str, dict[str, Any]]:
    return {}


def fold(event: str, needs: Any, flags: Any) -> bool:
    return True


def every_unit_holds_the_required_check(state: Any) -> tuple[str, str | None]:
    # ruleid: lab-required-reads-every-unit
    return _target(state, list(state.units))


def every_gate_decides_the_required_check(state: Any) -> str:
    # ruleid: lab-required-reads-every-unit
    return github_gate.concluded(_needs(state), EVENTS[state.tier], state.flags, fold)


def the_deciding_units_hold_the_required_check(state: Any) -> tuple[str, str | None]:
    # ok: lab-required-reads-every-unit
    return _target(state, github_gate.deciding(state))


def the_deciding_gates_conclude_the_required_check(state: Any) -> str:
    # ok: lab-required-reads-every-unit
    return github_gate.verdict(state, _needs(state), EVENTS[state.tier], fold)


def one_gate_reads_its_own_units(state: Any, gate: str) -> tuple[str, str | None]:
    # ok: lab-required-reads-every-unit
    return _target(state, state.gates[gate])


def the_units_themselves_hold_the_required_check(state: Any) -> tuple[str, str | None]:
    # ruleid: lab-required-reads-every-unit
    return _target(state, state.units)


def the_unit_names_hold_the_required_check(state: Any) -> tuple[str, str | None]:
    # ruleid: lab-required-reads-every-unit
    return _target(state, list(state.units.keys()))


def the_sorted_units_hold_the_required_check(state: Any) -> tuple[str, str | None]:
    # ruleid: lab-required-reads-every-unit
    return _target(state, sorted(state.units))


def the_unpacked_units_hold_the_required_check(state: Any) -> tuple[str, str | None]:
    # ruleid: lab-required-reads-every-unit
    return _target(state, [*state.units])


def each_unit_in_turn_holds_the_required_check(state: Any) -> tuple[str, str | None]:
    # ruleid: lab-required-reads-every-unit
    return _target(state, [ref for ref in state.units])


def every_gate_read_ahead_decides_the_required_check(state: Any) -> str:
    needs = _needs(state)
    # ruleid: lab-required-reads-every-unit
    return github_gate.concluded(needs, EVENTS[state.tier], state.flags, fold)
