"""Decide where the jobs of a called Tests file run, from GitHub's own run context and the protected actor list.

It holds the rule the runs-on expressions of those files held, so it needs no token: the operator's identity and the
organization's Apps on this repository's own branches, and the merge queue's groups and dev pushes. It admits only a
file GitHub names as dev's copy, so a branch's copy, and any other repository, stays on GitHub runners. In the Tests
jobs file it fails when that file, or a file it calls in turn, is not the graded commit's.
"""

import json
import os
import re
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

from scripts import ci_tests_file
from scripts.ci_runner_trust import ACTORS, CLASS_POOLS, HOSTED, QUEUE_POOLS, validate_actors
from scripts.ci_tests_file import POOLS, REPOSITORY

TESTS_FILE = f"/{ci_tests_file.JOBS}@"
DEV_FILE = re.compile(re.escape(f"{REPOSITORY}/{ci_tests_file.FOLDER}/") + r"[\w-]+\.yml@refs/heads/dev")


def refusal(run: Mapping[str, str], head: str | None, policy: dict[str, Any]) -> str | None:
    """Return why the run stays on GitHub runners, or None. head is the repository a pull request comes from."""
    event, actor, trigger = run["GITHUB_EVENT_NAME"], run["GITHUB_ACTOR"], run["GITHUB_TRIGGERING_ACTOR"]
    if not DEV_FILE.fullmatch(run["JOB_WORKFLOW_REF"]):
        return f"{run['JOB_WORKFLOW_REF'] or 'an unnamed workflow'} is not dev's copy of a workflow of {REPOSITORY}"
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


def _head(event: dict[str, Any]) -> str | None:
    pull = cast("dict[str, Any]", event.get("pull_request") or {})
    head = cast("dict[str, Any]", pull.get("head") or {})
    return cast("dict[str, Any]", head.get("repo") or {}).get("full_name")


def main() -> int:
    run = os.environ
    if run["GITHUB_REPOSITORY"] == REPOSITORY and TESTS_FILE in run["JOB_WORKFLOW_REF"]:
        changed = ci_tests_file.differing(run["GITHUB_SHA"], run["LOADED"])
        for path in changed:
            print(f"::error::{path} at the graded commit is not the file this run loaded")
        if changed:
            return 1
    policy: dict[str, Any] = json.loads(Path(ACTORS).read_text())
    validate_actors(policy)
    refused = refusal(run, _head(json.loads(Path(run["GITHUB_EVENT_PATH"]).read_text())), policy)
    chosen = runners(run["GITHUB_EVENT_NAME"], refused)
    with Path(run["GITHUB_OUTPUT"]).open("a") as outputs:
        outputs.writelines(f"{pool}={runner}\n" for pool, runner in chosen.items())
    print(f"Admission: {', '.join(chosen.values())}: {refused or 'admitted'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
