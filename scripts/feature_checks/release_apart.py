"""Live check that a release runs in its own workflow behind its own lock and that its gate never waits for it."""

from pathlib import Path
from typing import Any

import yaml

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"
LOCK = "release-version"
START = 'python -m scripts.ci_gate_dispatch start-release --head "$HEAD" --gate "$GITHUB_RUN_ID"'


def _own_run_and_lock(release: dict[Any, Any]) -> bool:
    return (
        set(release[True]) == {"workflow_dispatch"}
        and set(release["jobs"]) == {"promote"}
        and release["jobs"]["promote"].get("concurrency") == {"group": LOCK, "cancel-in-progress": False}
    )


def _only_starts(job: dict[str, Any]) -> bool:
    steps: list[dict[str, Any]] = job["steps"]
    return [step["run"].strip() for step in steps if "run" in step] == [START] and not any(
        "script" in step.get("with", {}) for step in steps
    )


def apart() -> bool:
    """Whether the gate only starts the release, which runs in a run and behind a lock of its own."""
    workflows = {path.name: yaml.safe_load(path.read_text(encoding="utf-8")) for path in WORKFLOWS.glob("*.yml")}
    release = workflows.pop("promote.yml")
    jobs = [job for workflow in workflows.values() for job in workflow["jobs"].values()]
    return (
        _own_run_and_lock(release)
        and _only_starts(workflows["test.yml"]["jobs"]["promote"])
        and not any("/promote.yml" in job.get("uses", "") for job in jobs)
        and not any(LOCK in str(held.get("concurrency")) for held in [*workflows.values(), *jobs])
    )
