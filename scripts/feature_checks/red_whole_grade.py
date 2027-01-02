"""Live check that the installed CI lab refuses a promotion whose whole lab grade ended red before a newer push to dev
superseded it, asked of the gate's own read and target over grades in memory."""

from typing import Any

REPO, HEAD, DEV = "https://github.com/probe/probe", "a" * 40, "c" * 40


def _grade(run: str, conclusion: str, superseded: bool) -> dict[str, Any]:
    required = {"status": "completed", "conclusion": conclusion}
    return {
        "run": run,
        "class": "promotion",
        "lane": "dev",
        "superseded": superseded,
        "conclusion": conclusion,
        "checks": {"required": required},
    }


def _gate(*grades: dict[str, Any]) -> tuple[str, str | None, str]:
    """Return the status, conclusion and whole grade line of a green promotion gate whose dev head has these grades."""
    from scripts.ci_lab import github_gate
    from scripts.ci_lab.grade_state import Flags, State
    from scripts.ci_lab.units import Priority

    tier = int(Priority.PULL_REQUEST)
    state = State("gate", REPO, HEAD, "b" * 40, tier, f"promotion/{DEV}", "t", "g", Flags(), {}, [])
    state.promotion = DEV
    state.outputs[github_gate.WHOLE] = {github_gate.WHOLE: "pending"}
    held = {DEV: grades}
    github_gate.refresh(state, None, held.__getitem__, 1000)
    return *github_gate.target(state, "completed", "success"), github_gate.whole_line(state)


def refused() -> bool:
    """Whether a superseded red grade ends the gate failure and is named, a green one of the same head still wins, and
    one that was cut short or ended without a verdict leaves the gate open."""
    red = _grade("red", "failure", True)
    status, conclusion, line = _gate(red)
    green = _gate(red, _grade("green", "success", True))[:2]
    cut = [_gate(_grade("cut", result, True))[:2] for result in ("cancelled", "neutral")]
    named = (status, conclusion) == ("completed", "failure") and line.endswith("ended failure: red.")
    return named and green == ("completed", "success") and cut == [("in_progress", None)] * 2
