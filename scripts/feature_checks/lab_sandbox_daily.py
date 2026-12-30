"""Live check that the lab sandbox tests run daily on dev under real bubblewrap and that a red run is told."""

from pathlib import Path
from typing import Any

import yaml

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"
DEV_REF = "github.event_name == 'schedule' && 'refs/heads/dev' ||"
PROOF = (
    "sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0\n",
    "bwrap --dev-bind / / --unshare-net true\n",
    "python -m pytest tests/ci_lab/test_sandbox.py tests/ci_lab/test_run_static.py tests/ci_lab/test_run_tests.py ",
    "if grep -q SKIPPED ",
    "exit 1\nfi\n",
)


def _workflow(name: str) -> dict[Any, Any]:
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))


def holds() -> bool:
    """Whether a schedule runs the lab sandbox tests isolated on dev and its failed run reaches the master."""
    from scripts.swarm import dev_push_watch

    daily = _workflow("lab-sandbox.yml")
    job = daily["jobs"]["lab-sandbox"]
    steps = job["steps"]
    commands = "\n".join(step.get("run", "") for step in steps)
    places = [commands.find(part) for part in PROOF]
    return (
        "schedule" in daily[True]
        and DEV_REF in steps[0]["with"]["ref"]
        and -1 not in places
        and places == sorted(places)
        and not any({"if", "continue-on-error"} & part.keys() for part in (job, *steps))
        and any(
            repo == dev_push_watch.REPO and "event=schedule&" in path for repo, path in dev_push_watch.SCHEDULED_RUNS
        )
    )
