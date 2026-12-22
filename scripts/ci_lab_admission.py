"""Decide where the jobs of a called Tests file run, from GitHub's own run context and the protected actor list.

It holds the rule the runs-on expressions of those files held, so it needs no token: the operator's identity and the
organization's Apps on this repository's own branches, and the merge queue's groups and dev pushes. It admits only a
file GitHub names as dev's copy, so a branch's copy, and any other repository, stays on GitHub runners. COMPARES
names every file that may admit, and says whether its admission also fails when the called files are not the graded
commit's. tests-jobs.yml compares itself and every file it calls in turn, so those files do not compare again.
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

COMPARES = {
    ci_tests_file.JOBS: True,
    ci_tests_file.LAB_JOBS: False,
    "brain-smoke.yml": False,
    "events-smoke.yml": False,
    "feature-suite.yml": False,
    "helm-kind.yml": False,
    "hierarchy-cpu.yml": False,
    "hive-join.yml": False,
    "ledger-load.yml": False,
    "semgrep.yml": False,
    "swarm-node-smoke.yml": False,
    "swarm-smoke.yml": False,
    "tick-equivalence.yml": False,
    "writer-lock.yml": False,
}
FILE = re.compile(re.escape(f"{REPOSITORY}/{ci_tests_file.FOLDER}/") + r"([\w-]+\.yml)@(.+)")
DEV = "refs/heads/dev"


def refusal(run: Mapping[str, str], head: str | None, policy: dict[str, Any]) -> str | None:
    """Return why the run stays on GitHub runners, or None. head is the repository a pull request comes from."""
    event, actor, trigger = run["GITHUB_EVENT_NAME"], run["GITHUB_ACTOR"], run["GITHUB_TRIGGERING_ACTOR"]
    named = FILE.fullmatch(run["JOB_WORKFLOW_REF"])
    if named is None or named[1] not in COMPARES or named[2] != DEV:
        return f"{run['JOB_WORKFLOW_REF'] or 'an unnamed workflow'} is not dev's copy of a file that may admit"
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
    named = FILE.fullmatch(run["JOB_WORKFLOW_REF"])
    if run["GITHUB_REPOSITORY"] == REPOSITORY and named and COMPARES.get(named[1], True):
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
