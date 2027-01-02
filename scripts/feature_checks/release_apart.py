"""Live check that a release runs in its own workflow behind its own lock and that its gate never waits for its end."""

from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch

import yaml

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"
LOCK = "release-version"
START = 'python -m scripts.ci_gate_dispatch start-release --head "$HEAD" --gate "$GITHUB_RUN_ID"'
ACTIONS = {"actions/checkout", "actions/setup-python", "actions/create-github-app-token"}
RELEASES = ("/promote.yml", " promote.yml", "start-release")
WAITS = ("run watch", "wait-on", "wait-for")


def _own_run_and_lock(release: dict[Any, Any]) -> bool:
    return (
        set(release[True]) == {"workflow_dispatch"}
        and set(release["jobs"]) == {"promote"}
        and release["jobs"]["promote"].get("concurrency") == {"group": LOCK, "cancel-in-progress": False}
    )


def _only_starts(job: dict[str, Any]) -> bool:
    steps: list[dict[str, Any]] = job["steps"]
    return [step["run"].strip() for step in steps if "run" in step] == [START] and {
        step["uses"].split("@")[0] for step in steps if "uses" in step
    } <= ACTIONS


def _ends_once_listed() -> bool:
    """Whether the installed start ends while the release it sent is still queued, played against a made up GitHub."""
    from scripts import ci_gate_dispatch

    listed: list[dict[str, Any]] = []
    queued = {"id": 2, "status": "queued", "conclusion": None, "display_title": f"Release of {'a' * 40} from gate 1"}

    def api(_: str) -> Any:
        return {"workflow_runs": list(listed)}

    def run(*_: str) -> str:
        listed.append(queued)
        return ""

    with (
        patch.object(ci_gate_dispatch, "_api", api),
        patch.object(ci_gate_dispatch, "_run", run),
        patch.object(ci_gate_dispatch.time, "sleep", Mock(side_effect=TimeoutError)),
    ):
        try:
            ci_gate_dispatch.start_release("o/r", "a" * 40, 1)
        except TimeoutError:
            return False
    return listed == [queued]


def apart() -> bool:
    """Whether the gate only starts the release, which runs in a run and behind a lock of its own."""
    workflows = {path.name: yaml.safe_load(path.read_text(encoding="utf-8")) for path in WORKFLOWS.glob("*.yml")}
    release = workflows.pop("promote.yml")
    gate = workflows["test.yml"]
    start = gate["jobs"].pop("promote")
    jobs = [job for workflow in workflows.values() for job in workflow["jobs"].values()]
    return (
        _own_run_and_lock(release)
        and _only_starts(start)
        and not any(word in str(job) for job in jobs for word in RELEASES)
        and not any(word in str(job) for job in gate["jobs"].values() for word in WAITS)
        and not any(LOCK in str(held.get("concurrency")) for held in [*workflows.values(), *jobs, start])
        and _ends_once_listed()
    )
