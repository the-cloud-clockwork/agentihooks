"""Decide where the jobs of a called Tests file run, from GitHub's own run context and the protected actor list.

It holds the rule the runs-on expressions of those files held, so it needs no token: the operator's identity and the
organization's Apps on this repository's own branches, and the merge queue's groups and dev pushes. It admits only as
dev's copy of lab-admission.yml, so a branch's copy, and any other repository, stays on GitHub runners.
"""

import json
import os
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from scripts.ci_runner_trust import ACTORS, CLASS_POOLS, HOSTED, QUEUE_POOLS, validate_actors

REPOSITORY = "the-cloud-clockwork/agentihooks"
WORKFLOW = f"{REPOSITORY}/.github/workflows/lab-admission.yml@refs/heads/dev"
POOLS = ("light", "standard", "batch")


def refusal(run: Mapping[str, str], head: str | None, policy: dict[str, Any]) -> str | None:
    """Return why the run stays on GitHub runners, or None. head is the repository a pull request comes from."""
    event, actor, trigger = run["GITHUB_EVENT_NAME"], run["GITHUB_ACTOR"], run["GITHUB_TRIGGERING_ACTOR"]
    if run["JOB_WORKFLOW_REF"] != WORKFLOW:
        return f"admission runs as {run['JOB_WORKFLOW_REF'] or 'an unnamed workflow'}, not {WORKFLOW}"
    if run["GITHUB_REPOSITORY"] != REPOSITORY:
        return f"{run['GITHUB_REPOSITORY']} is not {REPOSITORY}"
    if event == "pull_request_target":
        return "a pull_request_target run never reaches a home lab runner"
    if event == "pull_request" and head != REPOSITORY:
        return f"the pull request comes from {head or 'no repository'}"
    members, queue = policy["actors"], policy["queue_actor"]
    if actor in members and trigger in members:
        return None
    queued = event == "merge_group" or event == "push" and run["GITHUB_REF"] == "refs/heads/dev"
    if queued and actor == queue and trigger in (queue, *members):
        return None
    return f"{actor or 'nobody'}, started by {trigger or 'nobody'}, is not on the protected actor list"


def runners(event: str, refused: str | None) -> dict[str, str]:
    if refused:
        return dict.fromkeys(POOLS, HOSTED)
    labels = {pool: CLASS_POOLS[pool] for pool in POOLS}
    return {pool: QUEUE_POOLS.get(label, label) if event == "merge_group" else label for pool, label in labels.items()}


def main() -> int:
    policy = json.loads(Path(ACTORS).read_text())
    validate_actors(policy)
    payload = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    repository = ((payload.get("pull_request") or {}).get("head") or {}).get("repo") or {}
    refused = refusal(os.environ, repository.get("full_name"), policy)
    chosen = runners(os.environ["GITHUB_EVENT_NAME"], refused)
    with Path(os.environ["GITHUB_OUTPUT"]).open("a") as outputs:
        outputs.writelines(f"{pool}={runner}\n" for pool, runner in chosen.items())
    print(f"Admission: {', '.join(chosen.values())}: {refused or 'admitted'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
