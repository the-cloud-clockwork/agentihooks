from collections.abc import Callable
from typing import Any

OUTPUT = "github-gate-results"
WHOLE = "lab-whole-grade"

Target = Callable[[Any, str, str | None], tuple[str, str | None]]


def conclusion(results: dict[str, str]) -> str | None:
    return None if "pending" in results.values() else "success"


def reads_the_gate_run_alone() -> Target:
    # ruleid: lab-gate-target-leaves-out-the-whole-grade
    def target(state: Any, status: str, result: str | None) -> tuple[str, str | None]:
        external = state.outputs.get(OUTPUT)
        if status == "completed" and external and conclusion(external) is None:
            return "in_progress", None
        return status, result

    return target


def reads_both_needs() -> Target:
    # ok: lab-gate-target-leaves-out-the-whole-grade
    def target(state: Any, status: str, result: str | None) -> tuple[str, str | None]:
        if status != "completed":
            return status, result
        for external in (state.outputs.get(OUTPUT), state.outputs.get(WHOLE)):
            if external and conclusion(external) is None:
                return "in_progress", None
        return status, result

    return target
