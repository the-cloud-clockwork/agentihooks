import json
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import ci_queue_retry
from scripts.swarm import queue_admission

pytestmark = pytest.mark.unit
ROOT = Path(__file__).resolve().parents[1]
INCIDENTS = json.loads((ROOT / "tests/fixtures/queue_retry_timeout.json").read_text())


def eligible(incident: dict[str, Any]) -> dict[str, Any]:
    removal = {**incident["exit"], "beforeCommit": {"oid": incident["exit"]["beforeCommit"]}}
    return {
        "number": incident["pull"],
        "id": "PR_timeout",
        "state": "OPEN",
        "baseRefName": "dev",
        "isDraft": False,
        "mergeable": "MERGEABLE",
        "reviewDecision": None,
        "isInMergeQueue": False,
        "commits": {
            "nodes": [
                {
                    "commit": {
                        "oid": incident["head"],
                        "committedDate": "2026-12-04T00:00:00Z",
                        "statusCheckRollup": {
                            "state": "SUCCESS",
                            "contexts": {
                                "nodes": [
                                    {"name": "Gate — Protected", "status": "COMPLETED", "conclusion": "SUCCESS"},
                                    {"name": "Gate — Required", "status": "COMPLETED", "conclusion": "SUCCESS"},
                                ],
                                "pageInfo": {"hasNextPage": False},
                            },
                        },
                    }
                }
            ],
        },
        "timelineItems": {"nodes": [removal], "pageInfo": {"hasPreviousPage": False}},
        "headUpdates": {"nodes": []},
    }


def wire(
    monkeypatch: pytest.MonkeyPatch,
    incident: dict[str, Any],
    pull: dict[str, Any],
    failed: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    run = deepcopy(incident["group"])
    calls: list[str] = []

    def api(path: str, *flags: str) -> str:
        calls.append(path)
        if path.startswith("repos/o/r/actions/runs/"):
            return json.dumps(run)
        assert path == "graphql"
        query = next(flag for flag in flags if flag.startswith("query="))
        if "enqueuePullRequest" in query:
            calls.append("enqueue")
            assert f"head={incident['head']}" in flags
            pull["isInMergeQueue"] = True
            return json.dumps({"data": {"enqueuePullRequest": {"mergeQueueEntry": {"id": "entry"}}}})
        return json.dumps({"data": {"repository": {"pullRequest": pull}}})

    monkeypatch.setattr(ci_queue_retry, "_api", api)
    monkeypatch.setattr(ci_queue_retry, "run_for_pull", lambda *args: run)
    monkeypatch.setattr(ci_queue_retry, "failed_jobs", lambda *args: failed or [])
    monkeypatch.setattr(queue_admission, "building", lambda *args: 0)
    monkeypatch.chdir(ROOT)
    return run, calls


@pytest.mark.feature("queue-timeout-exit-recovery")
@pytest.mark.parametrize("incident", INCIDENTS, ids=lambda item: str(item["pull"]))
def test_incident_completion_recovers_the_same_head_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str], incident: dict[str, Any]
) -> None:
    pull = eligible(incident)
    run, calls = wire(monkeypatch, incident, pull)
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    terminal = run["conclusion"]
    run.update(status="in_progress", conclusion=None)
    assert ci_queue_retry.main(["--repo", "o/r", "--pull", str(incident["pull"])]) == 0
    assert json.loads(capsys.readouterr().out)["requeue"] is False
    run.update(status="completed", conclusion=terminal)
    assert ci_queue_retry.main(["--repo", "o/r", "--run-id", str(run["id"])]) == 0
    decision = json.loads(capsys.readouterr().out)
    assert decision["requeue"] is True
    assert "timeout" in decision["reason"]
    assert f"timeout_run={run['id']}\n" in output.read_text()
    monkeypatch.setenv("QUEUE_RETRY_TIMEOUT_RUN", str(run["id"]))
    with queue_admission.using(5):
        ci_queue_retry.enqueue("o/r", incident["pull"], incident["head"])
        ci_queue_retry.enqueue("o/r", incident["pull"], incident["head"])
    assert pull["isInMergeQueue"] is True
    assert calls.count("enqueue") == 1


@pytest.mark.feature("queue-timeout-exit-recovery")
@pytest.mark.parametrize(
    ("path", "value"),
    [
        (("pull", "timelineItems", "nodes", 0, "reason"), "manual"),
        (("pull", "timelineItems", "nodes", 0, "reason"), "merged"),
        (("pull", "state"), "CLOSED"),
        (("pull", "isDraft"), True),
        (("pull", "baseRefName"), "main"),
        (("pull", "mergeable"), "CONFLICTING"),
        (("pull", "commits", "nodes", 0, "commit", "committedDate"), "2026-12-05T00:00:00Z"),
        (("pull", "headUpdates", "nodes"), [{"createdAt": "2026-12-05T00:00:00Z"}]),
        (("pull", "commits", "nodes", 0, "commit", "statusCheckRollup"), None),
        (("pull", "commits", "nodes", 0, "commit", "statusCheckRollup", "state"), "FAILURE"),
        (("pull", "commits", "nodes", 0, "commit", "statusCheckRollup", "contexts", "nodes"), []),
        (("pull", "commits", "nodes", 0, "commit", "statusCheckRollup", "contexts", "pageInfo", "hasNextPage"), True),
        (("pull", "reviewDecision"), "CHANGES_REQUESTED"),
        (("pull", "timelineItems", "nodes"), eligible(INCIDENTS[0])["timelineItems"]["nodes"] * 2),
        (("pull", "timelineItems", "pageInfo", "hasPreviousPage"), True),
        (("run", "head_sha"), "different"),
        (("run", "run_attempt"), 2),
        (("run", "status"), "in_progress"),
    ],
)
def test_timeout_refusals_do_not_issue_an_enqueue(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], path: tuple[str | int, ...], value: Any
) -> None:
    incident = INCIDENTS[0]
    pull = eligible(incident)
    run, _ = wire(monkeypatch, incident, pull)
    target: Any = {"pull": pull, "run": run}
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    ci_queue_retry.main(["--repo", "o/r", "--pull", str(incident["pull"])])
    decision = json.loads(capsys.readouterr().out)
    assert decision["requeue"] is False
    assert decision["reason"]
    assert pull["isInMergeQueue"] is False


@pytest.mark.feature("queue-timeout-exit-recovery")
@pytest.mark.parametrize(
    "failed",
    [
        [{"name": "unit (3.12, 1)", "text": "===== 1 failed in 0.1s ====="}],
        [{"name": "lint", "text": "failure"}],
        [{"name": "unit rerun (3.12, 1)", "text": "The runner has received a shutdown signal"}],
    ],
)
def test_timeout_keeps_real_group_failures_refused(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], failed: list[dict[str, Any]]
) -> None:
    incident = INCIDENTS[0]
    wire(monkeypatch, incident, eligible(incident), failed)
    ci_queue_retry.main(["--repo", "o/r", "--run-id", str(incident["group"]["id"])])
    assert json.loads(capsys.readouterr().out)["requeue"] is False


@pytest.mark.feature("queue-timeout-exit-recovery")
@pytest.mark.parametrize("change", ["manual", "red", "moved", "full", "unreadable"])
def test_privileged_timeout_rechecks_eligibility_and_common_admission(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    incident = INCIDENTS[0]
    pull = eligible(incident)
    wire(monkeypatch, incident, pull)
    monkeypatch.setenv("QUEUE_RETRY_TIMEOUT_RUN", str(incident["group"]["id"]))
    if change == "manual":
        pull["timelineItems"]["nodes"][-1]["reason"] = "manual"
    elif change == "red":
        pull["commits"]["nodes"][0]["commit"]["statusCheckRollup"]["state"] = "FAILURE"
    elif change == "moved":
        pull["commits"]["nodes"][0]["commit"]["oid"] = "new"
    else:
        monkeypatch.setattr(queue_admission, "building", lambda *args: 5 if change == "full" else None)
    with queue_admission.using(5):
        result = ci_queue_retry.enqueue("o/r", incident["pull"], incident["head"])
    assert result.get("waiting")
    assert pull["isInMergeQueue"] is False


@pytest.mark.feature("queue-timeout-exit-recovery")
def test_timeout_identity_reaches_only_the_privileged_recheck() -> None:
    workflow = yaml.safe_load((ROOT / ".github/workflows/queue-retry.yml").read_text())
    steps = {step.get("name"): step for step in workflow["jobs"]["retry"]["steps"]}
    assert steps["Requeue the pull request once"]["env"]["QUEUE_RETRY_TIMEOUT_RUN"] == (
        "${{ steps.classify.outputs.timeout_run }}"
    )
