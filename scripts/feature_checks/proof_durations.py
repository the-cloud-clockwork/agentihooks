"""Live check that the legs of the optional coverage proof split and judge on the stored durations the full check keeps,
read from the two workflows and the two job composites of the proof."""

import sys
from pathlib import Path
from typing import Any

import yaml

GITHUB = Path(__file__).resolve().parents[2] / ".github"
KEPT = "Take the times an earlier gate kept"
BASE = "Keep the exact base and scope for the report"
PLAN, LEGS = "proofs/coverage-loss", "proofs/focused-tests"
PROOF = "github.event.inputs.proof == 'coverage-loss'"
FILE = "durations-key"
SOFTENED = "continue-on-error"
Step = dict[str, Any]


def _read(path: Path) -> dict[Any, Any]:
    found: dict[Any, Any] = yaml.safe_load(path.read_text(encoding="utf-8"))
    return found


def _given(step: Step) -> Step:
    given: Step = step.get("with") or {}
    return given


def _only(steps: list[Step], key: str, value: str) -> int:
    """The index of the one step whose field, or whose input when the field names one, holds the value, else -1."""
    found = [
        index for index, step in enumerate(steps) if value in str(step.get(key, "")) or value == _given(step).get(key)
    ]
    return found[0] if len(found) == 1 else -1


def _planned(steps: list[Step], kept: Step) -> bool:
    """Whether the plan looks up the list the full check restores and records its key in the artifact of the legs."""
    lookup, record, base = _only(steps, "path", kept["path"]), _only(steps, "run", FILE), _only(steps, "name", BASE)
    if not 0 <= lookup < record < base:
        return False
    asked, key = steps[lookup]["with"], f"${{{{ steps.{steps[lookup].get('id')}.outputs.cache-matched-key }}}}"
    return (
        asked.get("restore-keys") == kept["restore-keys"]
        and str(asked.get("key", "")).startswith(kept["restore-keys"])
        and key in (steps[record].get("env") or {}).values()
    )


def _taken(steps: list[Step], path: str) -> bool:
    """Whether a leg restores exactly the recorded list, red when it is gone, and adopts it before its timed tests."""
    read, restore = _only(steps, "run", FILE), _only(steps, "path", path)
    adopt, timed = _only(steps, "run", "tests.dev_durations"), _only(steps, "name", "Run selected tests")
    if not 0 <= read < restore < adopt < timed:
        return False
    wanted = {"path": path, "key": f"${{{{ steps.{steps[read].get('id')}.outputs.key }}}}", "fail-on-cache-miss": True}
    return (
        steps[restore]["with"] == wanted
        and steps[adopt].get("if") == PROOF
        and str(steps[restore].get("if", "")).startswith(PROOF)
        and not any(steps[index].get(SOFTENED) for index in (read, restore, adopt))
    )


def from_gate(github: Path = GITHUB) -> bool:
    """Whether the legs of the coverage proof take their stored durations from the same list as the full check."""
    split = _read(github / "workflows" / "test.yml")["jobs"]["split"]["steps"]
    kept = next((step["with"] for step in split if step.get("name") == KEPT), None)
    jobs = _read(github / "workflows" / "proofs.yml")["jobs"]
    carried = all(
        f'"job": "{job}"' in jobs[name]["with"]["command"]
        for name, job in (("coverage-loss-plan", PLAN), ("coverage-loss-head", LEGS))
    )
    planned, leg = (_read(github / "jobs" / job / "action.yml")["runs"]["steps"] for job in (PLAN, LEGS))
    return kept is not None and carried and _planned(planned, kept) and _taken(leg, kept["path"])


if __name__ == "__main__":
    sys.exit(0 if from_gate() else 1)
