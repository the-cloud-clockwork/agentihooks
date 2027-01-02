"""Live check that a bundle landing finds the green hive receipt of its tree on any branch, over a stand in for GitHub."""

import io
import json
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any
from unittest.mock import patch

from scripts.ci_prepush import hive_profiles

TREE = "candidate-tree"
INPUTS = {"hive-three": {"version": "current"}}
OTHER_TREE: dict[str, Any] = {"head_commit": {"tree_id": "other-tree"}}
RED: dict[str, Any] = {"conclusion": "failure"}
FORK: dict[str, Any] = {"head_repository": {"full_name": "stranger/agentihooks-bundle"}}


def landing(run: dict[str, Any] | None = None, receipt: dict[str, Any] | None = None) -> tuple[bool, str]:
    """Whether a landing accepts a green run's receipt with these fields of either changed, and what it printed."""
    listed = {
        "id": 7,
        "head_branch": "another-branch",
        "status": "completed",
        "conclusion": "success",
        "head_commit": {"tree_id": TREE},
        "head_repository": {"full_name": hive_profiles.REPO},
    } | (run or {})
    proof = {"tree": TREE, "inputs": INPUTS, "hives": {"hive-three": ["image:new"]}} | (receipt or {})
    job = {"id": 9, "name": "hive-profiles", "conclusion": "success"}
    answers = {
        "rev-parse": TREE,
        "branch --show-current": "landing-branch",
        "run list": "[]",
        "/commits/main": "current-core",
        "/workflows/tests.yml/runs": json.dumps({"workflow_runs": [listed]}),
        "/runs/7/jobs": json.dumps({"jobs": [job]}),
        "/jobs/9/logs": f"2027-01-02T01:17:46Z {hive_profiles.MARKER}{json.dumps(proof)}",
    }

    def command(_root: Path, *args: str) -> str:
        return next(answer for part, answer in answers.items() if part in " ".join(args))

    printed = io.StringIO()
    with (
        patch.object(hive_profiles, "command", command),
        patch.object(hive_profiles.hive_pins, "current", return_value=INPUTS),
        redirect_stdout(printed),
    ):
        accepted = hive_profiles.main(["--root", "."]) == 0
    return accepted, printed.getvalue()


def accepts(run: dict[str, Any] | None = None, receipt: dict[str, Any] | None = None) -> bool:
    return landing(run, receipt)[0]


def asks_hive_job_alone() -> bool:
    """Whether a moved hive is named and asks its profile job alone, while another bundle tree asks the whole run."""
    moved, asked = landing(receipt={"inputs": {"hive-three": {"version": "old"}}})
    changed, whole = landing(OTHER_TREE, {"tree": "other-tree"})
    job, full = "gh run rerun 7 --job 9", "gh workflow run tests.yml"
    named = all(part in asked for part in ("hive-three", '"old"', '"current"'))
    return (
        not moved
        and named
        and job in asked
        and full not in asked
        and not changed
        and full in whole
        and job not in whole
    )


def finds() -> bool:
    """Whether the receipt on another branch counts while another tree, other inputs, a red run and a fork do not."""
    refused = (
        accepts(OTHER_TREE, {"tree": "other-tree"}),
        accepts(receipt={"tree": "other-tree"}),
        accepts(receipt={"inputs": {"hive-three": {"version": "old"}}}),
        accepts(RED),
        accepts(FORK),
    )
    return accepts() and not any(refused)
