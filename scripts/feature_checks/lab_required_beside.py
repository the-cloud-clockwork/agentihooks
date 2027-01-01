"""Live check that the installed CI lab folds no mutation gate into the required check of a dev head, asked of the
scheduler's check targets over stored grades in memory."""

from typing import Any

REPO = "https://github.com/probe/probe"
GATES = {"lint": "static", "mutation-stats": "stats", "mutation": "mutant"}
SHARED = {"lint": "shared", "mutation": "shared"}


def _required(tier: int, mutation: str, outcomes: dict[str, str], gates: dict[str, str]) -> tuple[str, str | None]:
    from scripts.ci_lab import scheduler
    from scripts.ci_lab.grade_state import Flags, Slot, State

    installed: Any = scheduler
    state = State("run", REPO, "a" * 40, "b" * 40, tier, "dev", "t", "g", Flags(mutation=mutation), {}, [])
    state.required = list(installed._frame_required(tier, "none"))
    state.outputs["select"] = {"scope": "none"}
    state.gates = {**{job: [] for job in state.required}, **{gate: [kind] for gate, kind in gates.items()}}
    state.units = {
        kind: Slot(kind, kind, [kind], job=f"job:{kind}", outcome=outcomes.get(kind, ""), started=True)
        for kind in dict.fromkeys(gates.values())
    }
    return installed._checks(state)[scheduler.REQUIRED]


def beside() -> bool:
    """Whether a dev head's required check is green over a failed mutant and a running statistics unit, red over a
    failed unit of another gate and held open by a unit a mutation gate shares with another gate, and a pull request
    still waits for a running mutant."""
    from scripts.ci_lab.outcomes import FAILED, PASSED
    from scripts.ci_lab.units import Priority

    green = dict.fromkeys(GATES.values(), PASSED)
    dev = all(
        _required(tier, "false", {"static": PASSED, "mutant": FAILED}, GATES) == ("completed", "success")
        and _required(tier, "false", {**green, "static": FAILED}, GATES) == ("completed", "failure")
        and _required(tier, "false", {}, SHARED) == ("in_progress", None)
        for tier in (int(Priority.PROMOTION), int(Priority.BACKFILL))
    )
    pull = _required(int(Priority.PULL_REQUEST), "true", {"static": PASSED, "stats": PASSED}, GATES)
    return dev and pull == ("in_progress", None)
