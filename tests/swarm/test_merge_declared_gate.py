import json
import subprocess
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from scripts.feature_checks import merge_own_gate
from scripts.swarm import fresh_proof, merge_queue, ready
from scripts.swarm.store import SwarmError
from tests.swarm.test_merge_queue_direct import READ_PULL, GitHub
from tests.swarm.test_merge_queue_priority import unlimited_admission as unlimited_admission
from tests.swarm.test_ready import GREEN, URL, env, merging, tmp_path

_fixture = env, merging, tmp_path
GATE = "Gate — Required"
NAMED = [{"type": "required_status_checks", "parameters": {"required_status_checks": [{"context": "Lint"}]}}]
Jobs = list[tuple[str, str | None]]
RUNNING: Jobs = [("Python tests", None), (GATE, None)]
MISSING: Jobs = []
RED: Jobs = [("Python tests", "FAILURE"), (GATE, "FAILURE")]
SKIPPED: Jobs = [("Python tests", "SUCCESS"), (GATE, "SKIPPED")]
CANCELLED: Jobs = [("Python tests", "SUCCESS"), (GATE, "CANCELLED")]
PASSED: Jobs = [("Python tests", "SUCCESS"), (GATE, "SUCCESS")]
OWN = f"the repository's own gate {GATE}"


def workflow(jobs: dict[str, str]) -> dict[str, Any]:
    """The workflow tree of a head holding one file with ``jobs``."""
    text = "jobs:\n" + "".join(f"  {job}:\n    name: {name}\n" for job, name in jobs.items())
    return {"object": {"entries": [{"name": "ci.yml", "object": {"text": text}}]}}


class Repository(GitHub):
    """A repository whose dev rules name ``rules`` and whose workflow reports ``rounds``, one per read."""

    def __init__(
        self,
        rounds: list[Jobs],
        gate: str = GATE,
        rules: list[dict[str, Any]] | None = None,
        rollup: bool = True,
        queue: dict[str, str] | None = None,
    ) -> None:
        super().__init__(queue=queue, states=("UNSTABLE",), rollup=rollup)
        self.rounds, self.rules = list(rounds), rules or []
        self.tree = workflow({"tests": "Python tests", "gate": gate})

    def reported(self) -> dict[str, Any]:
        jobs = self.rounds.pop(0) if len(self.rounds) > 1 else self.rounds[0]
        run = {
            "databaseId": 1,
            "event": "pull_request",
            "workflow": {"id": "W", "name": "CI", "resourcePath": "/o/r/actions/workflows/ci.yml"},
        }
        nodes: list[dict[str, Any]] = [
            {
                "databaseId": number,
                "name": name,
                "conclusion": conclusion,
                "isRequired": False,
                "checkSuite": {"app": {"databaseId": 15368}, "workflowRun": run},
            }
            for number, (name, conclusion) in enumerate(jobs, 1)
        ]
        lint = {"databaseId": 9, "name": "Lint", "conclusion": "SUCCESS", "isRequired": bool(self.rules)}
        commit = {
            "id": "commit",
            "oid": "abc",
            "committedDate": "2026-12-25T01:00:00Z",
            "file": self.tree,
            "statusCheckRollup": {"contexts": {"nodes": [*nodes, lint], "pageInfo": {"hasNextPage": False}}},
            "checkSuites": {"nodes": [], "pageInfo": {"hasNextPage": False}},
        }
        return {"state": "OPEN", "headRefOid": "abc", "commits": {"nodes": [{"commit": commit}]}}

    def __call__(self, command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if command[2] == "repos/o/r/rules/branches/dev":
            return subprocess.CompletedProcess(command, 0, json.dumps(self.rules), "")
        reads_checks = "statusCheckRollup" in command[4]
        if ".github/workflows" in command[4] and not reads_checks:
            resource = {"commits": {"nodes": [{"commit": {"file": self.tree}}]}}
            return subprocess.CompletedProcess(command, 0, json.dumps({"data": {"resource": resource}}), "")
        if reads_checks and self.rollup:
            answer = {"data": {"resource": self.reported()}}
            return subprocess.CompletedProcess(command, 0, json.dumps(answer), "")
        done: subprocess.CompletedProcess[str] = super().__call__(command, **kwargs)
        return done


@pytest.fixture(autouse=True)
def slept(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Read pull requests through the real reader and record each poll instead of sleeping."""
    polls: list[float] = []
    monkeypatch.setattr(merge_queue.ledger_events, "view", READ_PULL)
    monkeypatch.setattr(merge_queue.time, "sleep", polls.append)
    return polls


HELD = [
    pytest.param(RUNNING, "it is still running or has not reported", id="running"),
    pytest.param(MISSING, "it is still running or has not reported", id="missing"),
    pytest.param(RED, f"failed: Python tests, {GATE}", id="red"),
    pytest.param(SKIPPED, "it ended without passing", id="skipped"),
    pytest.param(CANCELLED, "it ended without passing", id="cancelled"),
]


@pytest.mark.feature("merge-pass-declared-gate")
@pytest.mark.parametrize("queue", [None, {"id": "MQ_dev"}], ids=["squash", "queue"])
@pytest.mark.parametrize("jobs, why", HELD)
def test_a_declared_gate_that_is_not_green_holds_the_merge_and_says_why(
    jobs: Jobs, why: str, queue: dict[str, str] | None
) -> None:
    github = Repository([jobs], queue=queue)
    with pytest.raises(SwarmError) as caught:
        merge_queue.operate("queue", URL, github, attempts=2)
    assert str(caught.value) == f"{OWN} must be green on the current pull request head before merging; {why}"
    assert github.merged == [] and github.enqueued == []


@pytest.mark.feature("merge-pass-declared-gate")
def test_the_merge_waits_until_the_declared_gate_is_green(slept: list[float]) -> None:
    github = Repository([MISSING, RUNNING, PASSED])
    assert merge_queue.operate("queue", URL, github, attempts=5)["merge_commit"] == "m1"
    assert slept == [merge_queue.POLL, merge_queue.POLL]


@pytest.mark.feature("merge-pass-declared-gate")
def test_a_green_declared_gate_enters_the_merge_queue() -> None:
    github = Repository([PASSED], queue={"id": "MQ_dev"})
    assert merge_queue.operate("queue", URL, github)["queued"]


@pytest.mark.feature("merge-pass-declared-gate")
@pytest.mark.parametrize("queue", [None, {"id": "MQ_dev"}], ids=["squash", "queue"])
def test_a_declared_gate_whose_checks_cannot_be_read_holds_the_merge(queue: dict[str, str] | None) -> None:
    github = Repository([PASSED], rollup=False, queue=queue)
    with pytest.raises(SwarmError) as caught:
        merge_queue.operate("queue", URL, github, attempts=3)
    assert str(caught.value) == (
        f"{OWN} must be green on the current pull request head before merging; its checks could not be read"
    )
    assert github.merged == [] and github.enqueued == []


@pytest.mark.feature("merge-pass-declared-gate")
@pytest.mark.parametrize("rollup", [True, False], ids=["readable", "unreadable"])
def test_a_repository_that_declares_no_gate_merges_as_before(rollup: bool) -> None:
    github = Repository([[("Python tests", None)]], gate="Summary", rollup=rollup)
    assert merge_queue.operate("queue", URL, github)["merge_commit"] == "m1"


@pytest.mark.feature("merge-pass-declared-gate")
def test_rules_that_name_a_required_check_are_graded_without_the_declared_gate() -> None:
    github = Repository([RUNNING], rules=NAMED)
    assert merge_queue.operate("queue", URL, github)["merge_commit"] == "m1"


@pytest.mark.feature("merge-pass-declared-gate")
@pytest.mark.parametrize("jobs, why", HELD)
def test_the_merge_pass_keeps_the_task_while_the_declared_gate_holds_the_merge(
    merging: SimpleNamespace, jobs: Jobs, why: str
) -> None:
    merging.pulls[URL] = GREEN
    github = Repository([jobs])

    def queue(action: str, url: str, **options: Any) -> dict[str, Any]:
        return merge_queue.operate(action, url, github, **options)

    actions = merging.run(queuer=queue)
    assert actions == [
        f"could not queue {URL} for task t1: {OWN} must be green on the current pull request head before merging; {why}"
    ]
    assert merging.rows["t1"]["state"] == "pr" and github.merged == []
    record = ready.record(merging.store, "sw", "t1")
    assert record is not None and record["on"]["kind"] == "checks"


@pytest.mark.feature("merge-pass-declared-gate")
def test_the_session_check_fails_once_a_merge_ignores_the_declared_gate_or_holds_without_one() -> None:
    check = fresh_proof.CHECKS["merge-waits-own-gate"]
    assert check is merge_own_gate.held and check()
    for wrong in (False, True):
        with patch.object(merge_queue.ledger_events, "declares_gate", return_value=wrong):
            assert not check()
