"""Live check that the lab sandbox tests run daily on dev as the writer lock job runs them and that a red run is told."""

from pathlib import Path
from typing import Any

import yaml

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"
DEV_REF = "github.event_name == 'schedule' && 'refs/heads/dev' ||"


def _workflow(name: str) -> dict[Any, Any]:
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))


def holds() -> bool:
    """Whether a schedule starts the writer lock's lab sandbox steps on dev and its failed run reaches the master."""
    from scripts.swarm import dev_push_watch

    daily = _workflow("lab-sandbox.yml")
    checkout, *steps = daily["jobs"]["lab-sandbox"]["steps"]
    return (
        "schedule" in daily[True]
        and DEV_REF in checkout["with"]["ref"]
        and steps == _workflow("writer-lock.yml")["jobs"]["lab-sandbox"]["steps"][1:]
        and any(
            repo == dev_push_watch.REPO and "event=schedule&" in path for repo, path in dev_push_watch.SCHEDULED_RUNS
        )
    )
