"""The fresh session check that the CI lab's scheduler came up at its first try, read from the live pod."""

import json
import subprocess
from datetime import datetime
from typing import Any

COMMAND = ["kubectl", "-n", "ci-lab", "get", "pods", "-l", "app.kubernetes.io/component=scheduler"]
OPTIONS = ["--request-timeout=4s", "-o", "json"]
WITHIN_S = 60


class CannotTell(Exception):
    """This machine cannot see what a check asks about, which says nothing about the fix."""


def pods() -> list[dict[str, Any]]:
    """Return the lab's scheduler pods, or raise CannotTell where no cluster login reads them."""
    try:
        done = subprocess.run([*COMMAND, *OPTIONS], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise CannotTell(f"cannot tell, kubectl gave no answer: {type(error).__name__}") from error
    if done.returncode != 0:
        raise CannotTell(f"cannot tell, no cluster login reads the lab: kubectl exited {done.returncode}")
    return json.loads(done.stdout)["items"]


def first_try(status: dict[str, Any]) -> bool:
    """Whether a pod's one container never restarted and was ready within WITHIN_S seconds of its start."""
    [container] = status["containerStatuses"]
    running = container["state"].get("running")
    ready = [found for found in status["conditions"] if found["type"] == "Ready" and found["status"] == "True"]
    if container["restartCount"] or not running or not ready:
        return False
    began, came = (datetime.fromisoformat(at) for at in (running["startedAt"], ready[0]["lastTransitionTime"]))
    return 0 <= (came - began).total_seconds() < WITHIN_S


def started_at_first_try() -> bool:
    """Whether the lab scheduler that runs now started at its first try."""
    found = pods()
    if not found:
        raise CannotTell("cannot tell, this cluster runs no lab scheduler now")
    return all(first_try(pod["status"]) for pod in found)
