"""Live check that a push to dev runs only the short set and that only the full gate promotes, read from the workflows."""

from pathlib import Path
from typing import Any

import yaml

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"
SHORT = {"base", "lint", "tick-pattern-tree", "type-gate-tree", "docs", "private-words", "select", "tests"}
AFTER_SHORT = {"short-set", "gate", "swarm-image", "worker-image", "hive-worker-image", "hive-worker-contracts"}
PROVEN = {
    "hierarchy-cpu",
    "power-cut",
    "power-cut-whole",
    "tick-scale",
    "feature-suite",
    "tick-pattern-tree",
    "type-gate-tree",
    "promotion-ready",
}
RELEASES_ON = "github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/dev'"
ON_DEV = f"!cancelled() && {RELEASES_ON} && "


def _events(workflow: dict[Any, Any]) -> set[str]:
    found: str | dict[str, Any] | list[str] = workflow["on"] if "on" in workflow else workflow[True]
    return {found} if isinstance(found, str) else set(found)


def _short_only(push: dict[Any, Any], short: dict[Any, Any], gate: dict[Any, Any]) -> bool:
    return (
        _events(push) == {"push"}
        and set(push["jobs"]) <= AFTER_SHORT | {"short", "reserve"}
        and push["jobs"]["short"]["uses"] == "./.github/workflows/dev-short.yml"
        and {"select", "tests"} <= set(short["jobs"]) <= SHORT
        and not _events(gate) & {"push", "workflow_call", "schedule"}
    )


def _starts_release(job: dict[str, Any]) -> bool:
    steps: list[dict[str, Any]] = job.get("steps", [])
    return any("ci_gate_dispatch start-release" in str(step.get("run")) for step in steps)


def _gate_promotes(workflows: dict[str, dict[Any, Any]]) -> bool:
    callers = {
        (name, job)
        for name, workflow in workflows.items()
        for job, body in workflow["jobs"].items()
        if "/promote.yml" in body.get("uses", "")
    }
    starters = {
        (name, job)
        for name, workflow in workflows.items()
        for job, body in workflow["jobs"].items()
        if _starts_release(body)
    }
    if (
        callers
        or starters != {("test.yml", "promote")}
        or _events(workflows["promote.yml"]) != {"workflow_dispatch"}
        or workflows["promote.yml"]["jobs"]["promote"]["if"] != RELEASES_ON
    ):
        return False
    promote = workflows["test.yml"]["jobs"]["promote"]
    condition = promote["if"].removeprefix("${{").strip()
    return (
        condition.startswith(ON_DEV)
        and set(promote["needs"]) >= PROVEN
        and all(f"needs.{job}.result == 'success'" in condition for job in PROVEN)
    )


def split() -> bool:
    """Whether a push to dev starts the short set alone and the full run dispatched on dev is all that promotes."""
    workflows = {path.name: yaml.safe_load(path.read_text(encoding="utf-8")) for path in WORKFLOWS.glob("*.yml")}
    return _short_only(workflows["dev-push.yml"], workflows["dev-short.yml"], workflows["test.yml"]) and _gate_promotes(
        workflows
    )
