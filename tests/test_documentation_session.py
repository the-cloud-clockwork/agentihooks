import fcntl
import json
import os
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from hooks.classifier import settings as classifier_settings
from hooks.classifier.errors import ClassifierUnavailable
from hooks.classifier.result import Answer, DecisionResult
from hooks.context import documentation, documentation_session
from scripts.swarm import merge_queue
from scripts.swarm.store import SwarmError
from scripts.swarm_ledger import ledger
from tests.test_documentation_evidence import git, pull, repository, unrelated


class Ledger:
    def __init__(self):
        self.source = {
            "id": "t1",
            "title": "Add retry policy",
            "phase": "p1",
            "profile": "engineer",
            "state": "done",
            "pr_url": "https://example.test/pull/7",
        }
        self.added = []

    def task(self, slug, task_id):
        return self.source if task_id == "t1" else next((t for t in self.added if t["task"] == task_id), None)

    def add_task(self, slug, fields, by):
        self.added.append(fields)


@pytest.fixture
def world(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    root.mkdir()
    baseline = repository(root)
    ledger, jobs = Ledger(), []
    monkeypatch.setattr(
        documentation_session.documentation_evidence,
        "pull_request_diff",
        lambda url: git(root, "diff", baseline, "HEAD", "--", "policy.py"),
    )
    monkeypatch.setattr(documentation_session, "HOME", tmp_path / "state")
    monkeypatch.setattr(documentation_session, "LedgerClient", lambda **kwargs: ledger)
    monkeypatch.setattr(documentation_session, "fork_and_call", lambda fn, *args, **kwargs: jobs.append((fn, args)))
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "fixture")
    monkeypatch.setenv("AGENTIHOOKS_SWARM_TASK", "t1")
    monkeypatch.delenv("AGENTIHOOKS_CLASSIFIER_CHILD", raising=False)
    payload = {"session_id": "documentation-fixture", "cwd": str(root)}
    documentation_session.start(payload)
    (root / "policy.py").write_text("class WidgetPolicy:\n    retries = 3\n")
    git(root, "add", "policy.py")
    git(root, "commit", "-qm", "Add retry policy")
    return root, payload, ledger, jobs


def answer(needed=0.95, covered=0.05):
    def decide(*args, **kwargs):
        return DecisionResult(
            {
                "needed": Answer("yesno", noul=needed),
                "covered": Answer("yesno", noul=covered),
                "size": Answer("choice", choice="small", confidence=0.9),
            },
            source="fixture",
        )

    return decide


@pytest.mark.feature("documentation-session-skips-plan-sources")
def test_session_end_queues_one_documentation_task_with_source_and_docs_evidence(
    world: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, payload, ledger, jobs = world
    ledger.source.update(lane="eng", kind="code")
    monkeypatch.setattr(documentation.runner, "decide", answer())
    unrelated(root)
    documentation_session.end(payload)
    assert not ledger.added
    fn, args = jobs.pop()
    fn(*args)
    documentation_session.end(payload)
    for fn, args in jobs:
        fn(*args)
    assert len(ledger.added) == 1
    task = ledger.added[0]
    assert (task["profile"], task["lane"], task["kind"]) == ("documentation", "eng", "code")
    assert task["rank"] == "low"
    assert task["depends_on"] == ["t1"]
    assert task["phase"] == "p1"
    assert "handbook/policy.md" in task["description"]
    assert "small" in task["description"]
    assert "WidgetPolicy" in task["description"]
    assert "LoginRecovery" not in task["description"]


def test_a_source_task_without_a_pull_request_queues_documentation_with_no_diff_and_says_so(world, monkeypatch):
    root, payload, ledger, jobs = world
    del ledger.source["pr_url"]
    monkeypatch.setattr(documentation.runner, "decide", answer())
    (root / "login.py").write_text("class LoginRecovery:\n    attempts = 2\n")
    git(root, "add", "login.py")
    git(root, "commit", "-qm", "Recover the master login")
    documentation_session.end(payload)
    fn, args = jobs.pop()
    fn(*args)
    description = ledger.added[0]["description"]
    assert "Delivered pull request: none recorded on the source task, so no delivered diff is attached." in description
    assert "LoginRecovery" not in description
    assert "+class WidgetPolicy:" not in description


PULL = "https://github.com/example/repo/pull/7"
OLDER_PULL = "https://github.com/example/repo/pull/3"
LANDED = "https://github.com/example/repo/commit/" + "a" * 40
GH = """#!/usr/bin/env bash
case "$*" in
  "pr diff https://github.com/example/repo/pull/7 --color never") name=PulledWidget ;;
  "pr diff https://github.com/example/repo/pull/3 --color never") name=OlderWidget ;;
  "api repos/example/repo/commits/{sha} -H Accept: application/vnd.github.diff") name=LandedWidget ;;
  *) exit 1 ;;
esac
printf 'diff --git a/policy.py b/policy.py\\n--- a/policy.py\\n+++ b/policy.py\\n@@ -0,0 +1 @@\\n+class %s:\\n' "$name"
""".replace("{sha}", "a" * 40)
OTHER = LANDED.replace("a" * 40, "b" * 40)
OFF_DEV = LANDED.replace("a" * 40, "c" * 40)
COMMITS = {
    LANDED: ("ahead", "Add the widget; task t2"),
    OTHER: ("ahead", "Bring the defect; task t8"),
    OFF_DEV: ("diverged", "Red first; task t2"),
}


def answered(path: str, run: object) -> dict[str, Any]:
    """What GitHub answers to the compare and to the commit read of a known commit."""
    status, message = next(found for link, found in COMMITS.items() if link.rpartition("/")[2] in path)
    return {"status": status, "commit": {"message": message}}


def half_silent(path: str, run: object) -> dict[str, Any]:
    """What GitHub answers while it is silent about one of the commits a text mentions."""
    if OTHER.rpartition("/")[2] in path:
        raise SwarmError("gh: timed out")
    return answered(path, run)


def document(
    sources: dict[str, dict[str, Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    rest: Callable[[str, object], dict[str, Any]] = answered,
) -> dict[str, dict[str, Any]]:
    """The documentation task each finished source got, by source id, from sessions sharing one checkout."""
    root, tools = tmp_path / "repo", tmp_path / "tools"
    root.mkdir()
    tools.mkdir()
    repository(root)
    (tools / "gh").write_text(GH)
    (tools / "gh").chmod(0o755)
    added: dict[str, dict[str, Any]] = {}
    ledger = SimpleNamespace(
        task=lambda slug, key: sources.get(key) or added.get(key),
        add_task=lambda slug, fields, by: added.update({fields["task"]: fields}),
    )
    monkeypatch.setenv("PATH", f"{tools}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "fixture")
    monkeypatch.delenv("AGENTIHOOKS_CLASSIFIER_CHILD", raising=False)
    monkeypatch.setattr(documentation_session, "HOME", tmp_path / "state")
    monkeypatch.setattr(documentation_session, "LedgerClient", lambda **kwargs: ledger)
    monkeypatch.setattr(documentation_session, "fork_and_call", lambda fn, *args, **kwargs: fn(*args))
    monkeypatch.setattr(documentation.runner, "decide", answer())
    monkeypatch.setattr(merge_queue, "rest", rest)
    for task in sources:
        monkeypatch.setenv("AGENTIHOOKS_SWARM_TASK", task)
        documentation_session.start({"session_id": f"session-{task}", "cwd": str(root)})
    unrelated(root)
    for task in sources:
        documentation_session.end({"session_id": f"session-{task}", "cwd": str(root)})
    return {fields["depends_on"][0]: fields for fields in added.values()}


@pytest.mark.feature("documentation-evidence-from-own-source")
@pytest.mark.parametrize(
    ("kind", "recorded", "proof"),
    [
        ("code", "", {"evidence": LANDED}),
        ("code", OLDER_PULL, {"evidence": LANDED}),
        ("ci", LANDED, {"evidence": LANDED}),
        ("ops", "", {"evidence": LANDED}),
        ("tune", "", {"evidence": LANDED}),
        ("ops", LANDED, {"command": "apply", "output": "applied"}),
        ("troubleshoot", LANDED, {"evidence": LANDED.replace("a" * 40, "b" * 40)}),
    ],
)
def test_two_finished_sources_each_document_only_their_own_recorded_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str, recorded: str, proof: dict[str, str]
) -> None:
    sources = {
        "t1": {"id": "t1", "title": "Pulled", "state": "done", "pr_url": PULL},
        "t2": {"id": "t2", "title": "Landed", "state": "done", "kind": kind, "pr_url": recorded, "proof": proof},
    }
    tasks = document(sources, tmp_path, monkeypatch)
    assert sorted(tasks) == ["t1", "t2"]
    pulled, landed = tasks["t1"]["description"], tasks["t2"]["description"]
    assert f"Source task: t1. Delivered pull request: {PULL}.\n" in pulled
    assert f"Source task: t2. Delivered commit: {LANDED}.\n" in landed
    assert "+class PulledWidget:" in pulled
    assert "+class LandedWidget:" in landed
    assert not [name for name in ("LandedWidget", "OlderWidget", "LoginRecovery") if name in pulled]
    assert not [name for name in ("PulledWidget", "OlderWidget", "LoginRecovery") if name in landed]


@pytest.mark.feature("documentation-evidence-from-own-source")
@pytest.mark.parametrize(("kind", "evidence"), [("troubleshoot", LANDED), ("code", f"The defect came with {LANDED}")])
def test_a_commit_a_source_only_mentions_is_no_delivered_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str, evidence: str
) -> None:
    source = {"id": "t1", "title": "Pulled", "kind": kind, "pr_url": PULL, "proof": {"evidence": evidence}}
    description = document({"t1": source}, tmp_path, monkeypatch)["t1"]["description"]
    assert f"Delivered pull request: {PULL}.\n" in description
    assert "+class PulledWidget:" in description
    assert "LandedWidget" not in description


MIXED = f"The defect came with {OTHER}, red at {OFF_DEV}, the repair is {LANDED}. The short set is green {LANDED}"


@pytest.mark.feature("documentation-evidence-from-own-source")
@pytest.mark.parametrize(("kind", "recorded"), [("code", ""), ("code", OLDER_PULL), ("ops", "")])
def test_a_proof_with_text_documents_the_commit_the_done_gate_takes_as_its_own_and_no_other(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str, recorded: str
) -> None:
    source = {"id": "t2", "title": "Landed", "kind": kind, "pr_url": recorded, "proof": {"evidence": MIXED}}
    description = document({"t2": source}, tmp_path, monkeypatch)["t2"]["description"]
    assert f"Source task: t2. Delivered commit: {LANDED}.\n" in description
    assert description.count("diff --git") == 1
    assert "+class LandedWidget:" in description


@pytest.mark.feature("documentation-evidence-from-own-source")
def test_a_proof_with_text_only_gets_a_documentation_task_that_says_nothing_is_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = {"id": "t2", "title": "Landed", "kind": "code", "proof": {"evidence": "The short set is green"}}
    description = document({"t2": source}, tmp_path, monkeypatch)["t2"]["description"]
    assert "Delivered pull request: none recorded on the source task, so no delivered diff is attached." in description
    assert "diff --git" not in description


@pytest.mark.feature("documentation-evidence-from-own-source")
def test_a_split_source_documents_its_pull_request_beside_a_commit_its_text_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    halves = {"split": ["one", "two"], "pr_url": PULL, "proof": {"evidence": MIXED}}
    description = document({"t2": {"id": "t2", "title": "Split", **halves}}, tmp_path, monkeypatch)["t2"]["description"]
    assert f"Delivered pull request: {PULL}.\n" in description
    assert "LandedWidget" not in description


@pytest.mark.feature("documentation-evidence-from-own-source")
def test_a_silent_github_keeps_the_request_until_it_answers_for_a_commit_beside_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = {"id": "t2", "title": "Landed", "kind": "code", "pr_url": OLDER_PULL, "proof": {"evidence": MIXED}}
    assert document({"t2": source}, tmp_path, monkeypatch, half_silent) == {}
    [request] = (tmp_path / "state" / "documentation").glob("*.json")
    assert json.loads(request.read_text())["status"] == "pending"
    monkeypatch.setattr(merge_queue, "rest", answered)
    documentation_session.process(request)
    assert json.loads(request.read_text())["status"] == "queued"


@pytest.mark.feature("documentation-evidence-from-own-source")
def test_every_recorded_commit_adds_its_change_and_a_shared_file_is_named_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository(tmp_path)
    second = LANDED.replace("a" * 40, "b" * 40)
    section = "diff --git a/policy.py b/policy.py\n--- a/policy.py\n+++ b/policy.py\n@@ -0,0 +1 @@\n+class "
    diffs = {LANDED: f"{section}FirstWidget:\n", second: f"{section}SecondWidget:\n"}
    evidence = documentation_session.documentation_evidence
    monkeypatch.setattr(evidence, "commit_diff", diffs.__getitem__)
    result = evidence.collect(tmp_path, "", {"id": "t1", "proof": {"evidence": f"{LANDED} {second}"}})
    assert result["files"] == ["policy.py"]
    assert result["changes"] == diffs[LANDED] + diffs[second]


@pytest.mark.parametrize("task", ["master", "t9"])
def test_a_session_named_for_no_ledger_task_queues_no_documentation_task(world, monkeypatch, task):
    root, _, ledger, jobs = world
    monkeypatch.setattr(documentation.runner, "decide", answer())
    monkeypatch.setenv("AGENTIHOOKS_SWARM_TASK", task)
    payload = {"session_id": f"documentation-{task}", "cwd": str(root)}
    documentation_session.start(payload)
    (root / "limits.py").write_text("class WidgetLimits:\n    ceiling = 5\n")
    git(root, "add", "limits.py")
    git(root, "commit", "-qm", "Add widget limits")
    documentation_session.end(payload)
    fn, args = jobs.pop()
    fn(*args)
    assert ledger.added == []
    row = json.loads(args[0].read_text())
    assert row["status"] == "complete"
    assert row["verdict"] == {"needs_documentation": False, "size": "none", "source": "no ledger task"}


def test_a_swarm_session_without_a_task_queues_documentation_without_a_dependency(world, monkeypatch):
    root, _, ledger, jobs = world
    monkeypatch.setattr(documentation.runner, "decide", answer())
    monkeypatch.setenv("AGENTIHOOKS_SWARM_TASK", "")
    payload = {"session_id": "documentation-untasked", "cwd": str(root)}
    documentation_session.start(payload)
    (root / "limits.py").write_text("class WidgetLimits:\n    ceiling = 5\n")
    git(root, "add", "limits.py")
    git(root, "commit", "-qm", "Add widget limits")
    documentation_session.end(payload)
    fn, args = jobs.pop()
    fn(*args)
    assert len(ledger.added) == 1
    assert ledger.added[0]["depends_on"] == []


@pytest.mark.parametrize(("needed", "covered"), [(0.05, 0.05), (0.95, 0.95)])
def test_no_task_is_queued_for_nonbehavioral_or_already_documented_work(world, monkeypatch, needed, covered):
    _, payload, ledger, jobs = world
    monkeypatch.setattr(documentation.runner, "decide", answer(needed, covered))
    documentation_session.end(payload)
    fn, args = jobs.pop()
    fn(*args)
    assert ledger.added == []


def test_unavailable_classifier_keeps_a_retryable_request(world, monkeypatch):
    _, payload, ledger, jobs = world

    def unavailable(*args, **kwargs):
        raise ClassifierUnavailable("fixture unavailable")

    monkeypatch.setattr(documentation.runner, "decide", unavailable)
    documentation_session.end(payload)
    fn, args = jobs.pop()
    fn(*args)
    assert ledger.added == []
    assert json.loads(args[0].read_text())["status"] == "pending"
    monkeypatch.setattr(documentation.runner, "decide", answer())
    fn(*args)
    assert len(ledger.added) == 1


def test_documentation_tasks_do_not_generate_more_documentation_tasks(world, monkeypatch):
    _, payload, ledger, jobs = world
    ledger.source["profile"] = "documentation"
    monkeypatch.setattr(documentation.runner, "decide", answer())
    documentation_session.end(payload)
    fn, args = jobs.pop()
    fn(*args)
    assert ledger.added == []


@pytest.mark.feature("documentation-session-skips-plan-sources")
@pytest.mark.parametrize(("lane", "kind"), [("plan", "code"), ("eng", "plan")])
def test_plan_sources_finish_without_queuing_documentation(
    world: Any, monkeypatch: pytest.MonkeyPatch, lane: str, kind: str
) -> None:
    _, payload, ledger, jobs = world
    ledger.source.update(lane=lane, kind=kind)
    monkeypatch.setattr(documentation.runner, "decide", answer())
    documentation_session.end(payload)
    fn, args = jobs.pop()
    fn(*args)
    records = list((documentation_session.HOME / "documentation").glob("*.json"))
    assert len(records) == 1
    row = json.loads(records[0].read_text())
    assert row["status"] == "complete"
    assert row["verdict"]["needs_documentation"] is False
    assert ledger.added == []
    assert "documentation_task" not in row
    assert "notice" not in row


def test_classifier_children_schedule_no_documentation_work(world, monkeypatch):
    _, payload, ledger, jobs = world
    monkeypatch.setenv("AGENTIHOOKS_CLASSIFIER_CHILD", "1")
    documentation_session.end(payload)
    assert jobs == []
    assert ledger.added == []


def test_a_closing_agent_queues_documentation_with_its_source_dependency(world, monkeypatch):
    _, payload, ledger, jobs = world
    ledger.source["state"] = "pr"
    monkeypatch.setattr(documentation.runner, "decide", answer())
    documentation_session.end(payload)
    fn, args = jobs.pop()
    fn(*args)
    assert len(ledger.added) == 1
    assert ledger.added[0]["depends_on"] == ["t1"]
    assert json.loads(args[0].read_text())["status"] == "queued"


def test_standalone_completion_detaches_and_shows_one_notice_in_the_same_repository(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    root.mkdir()
    repository(root)
    monkeypatch.setattr(documentation_session, "HOME", tmp_path / "state")
    monkeypatch.delenv("AGENTIHOOKS_SWARM", raising=False)
    monkeypatch.delenv("AGENTIHOOKS_SWARM_TASK", raising=False)
    monkeypatch.delenv("AGENTIHOOKS_CLASSIFIER_CHILD", raising=False)
    monkeypatch.setattr(documentation.runner, "decide", answer())
    logged, notices, jobs = [], [], []
    monkeypatch.setattr(documentation_session, "log", lambda event, data: logged.append((event, data)))
    monkeypatch.setattr(documentation_session, "inject_context", notices.append)
    monkeypatch.setattr(documentation_session, "fork_and_call", lambda fn, *args, **kwargs: jobs.append((fn, args)))

    def no_ledger(**kwargs):
        raise AssertionError("standalone session must not create or contact a ledger")

    monkeypatch.setattr(documentation_session, "LedgerClient", no_ledger)
    payload = {"session_id": "standalone-fixture", "cwd": str(root)}
    documentation_session.start(payload)
    (root / "policy.py").write_text("class WidgetPolicy:\n    retries = 3\n")
    git(root, "add", "policy.py")
    git(root, "commit", "-qm", "Add retry policy")
    documentation_session.end(payload)
    assert len(jobs) == 1
    assert not logged
    fn, args = jobs.pop()
    fn(*args)
    assert any(data.get("needs_documentation") is True for _, data in logged)
    assert notices == []
    other = tmp_path / "other"
    other.mkdir()
    repository(other)
    documentation_session.start({"session_id": "other-repository", "cwd": str(other)})
    assert notices == []
    documentation_session.start({"session_id": "next-session", "cwd": str(root)})
    documentation_session.start({"session_id": "later-session", "cwd": str(root)})
    assert len(notices) == 1
    assert "Add retry policy" in notices[0]
    assert "init-agent" in notices[0]
    assert len(notices[0]) < 300


def test_an_unchanged_session_records_no_documentation_need(tmp_path, monkeypatch):
    repository(tmp_path)
    monkeypatch.setattr(documentation_session, "HOME", tmp_path / "state")
    monkeypatch.delenv("AGENTIHOOKS_SWARM", raising=False)
    monkeypatch.delenv("AGENTIHOOKS_CLASSIFIER_CHILD", raising=False)

    def forbidden(*args, **kwargs):
        raise AssertionError("unchanged work needs no model call")

    monkeypatch.setattr(documentation.runner, "decide", forbidden)
    monkeypatch.setattr(documentation_session, "fork_and_call", lambda fn, *args, **kwargs: fn(*args))
    payload = {"session_id": "unchanged-fixture", "cwd": str(tmp_path)}
    documentation_session.start(payload)
    documentation_session.end(payload)
    records = list((documentation_session.HOME / "documentation").glob("*.json"))
    assert len(records) == 1
    row = json.loads(records[0].read_text())
    assert row["status"] == "complete"
    assert row["verdict"]["needs_documentation"] is False


def test_pending_retries_rotate_past_three_retained_requests(world, monkeypatch):
    root, payload, ledger, jobs = world
    clock = Clock()
    monkeypatch.setattr(documentation_session, "time", clock)
    monkeypatch.setattr(documentation.runner, "decide", answer(0.05))
    documentation_session.end(payload)
    fn, args = jobs.pop()
    fn(*args)
    for index in range(4):
        retained = {"session_id": f"retained-{index}", "cwd": str(root)}
        documentation_session.start(retained)
        documentation_session.end(retained)
    pending = sorted(path for path in args[0].parent.glob("*.json") if path != args[0])
    for index, path in enumerate(pending, 1):
        os.utime(path, ns=(index, index))
    decisions = iter([answer(0.5), answer(0.5), answer(0.5), answer()])

    def decide(*args, **kwargs):
        return next(decisions, answer(0.5))(*args, **kwargs)

    monkeypatch.setattr(documentation.runner, "decide", decide)
    clock.at += documentation_session.WORKER_OPTIONS["timeout_sec"]
    fn(*args)
    assert ledger.added == []
    fn(*args)
    assert json.loads(pending[3].read_text())["status"] == "queued"
    assert len(ledger.added) == 1


def test_retry_batch_does_not_classify_another_session_before_it_ends(world, monkeypatch):
    root, payload, ledger, jobs = world
    documentation_session.start({"session_id": "still-working", "cwd": str(root)})
    calls = []

    def decide(state, *args, **kwargs):
        calls.append(state)
        return answer(0.05)(state, *args, **kwargs)

    monkeypatch.setattr(documentation.runner, "decide", decide)
    documentation_session.end(payload)
    fn, args = jobs.pop()
    fn(*args)
    assert len(calls) == 1
    assert ledger.added == []


def test_an_interrupted_worker_advances_the_pending_request_retry_order(world, monkeypatch):
    _, payload, _, jobs = world

    class Interrupted(BaseException):
        pass

    def interrupt(*args, **kwargs):
        raise Interrupted()

    monkeypatch.setattr(documentation.runner, "decide", interrupt)
    documentation_session.end(payload)
    fn, args = jobs.pop()
    os.utime(args[0], ns=(1, 1))
    with pytest.raises(Interrupted):
        fn(*args)
    assert args[0].stat().st_mtime_ns > 1


def test_commits_pulled_from_dev_are_not_delivered_by_the_session(tmp_path, monkeypatch):
    repository(tmp_path)
    monkeypatch.setattr(documentation_session, "HOME", tmp_path / "state")
    monkeypatch.delenv("AGENTIHOOKS_SWARM", raising=False)
    monkeypatch.delenv("AGENTIHOOKS_CLASSIFIER_CHILD", raising=False)

    def forbidden(*args, **kwargs):
        raise AssertionError("pulled work needs no model call")

    monkeypatch.setattr(documentation.runner, "decide", forbidden)
    monkeypatch.setattr(documentation_session, "fork_and_call", lambda fn, *args, **kwargs: fn(*args))
    payload = {"session_id": "fast-forward-fixture", "cwd": str(tmp_path)}
    documentation_session.start(payload)
    pull(tmp_path, "policy.py", "class WidgetPolicy:\n    retries = 3\n")
    documentation_session.end(payload)
    row = json.loads(next((documentation_session.HOME / "documentation").glob("*.json")).read_text())
    assert row["status"] == "complete"
    assert row["verdict"]["needs_documentation"] is False
    assert "notice" not in row


class Clock:
    def __init__(self, at=1000.0):
        self.at = at

    def time(self):
        return self.at


def failed_request(world, monkeypatch, decide):
    _, payload, ledger, jobs = world
    clock = Clock()
    monkeypatch.setattr(documentation_session, "time", clock)
    monkeypatch.setattr(documentation.runner, "decide", decide)
    documentation_session.end(payload)
    fn, args = jobs.pop()
    fn(*args)
    return args[0], ledger, clock


def unavailable(*args, **kwargs):
    raise ClassifierUnavailable("fixture unavailable")


def test_a_failed_request_records_its_attempt_and_next_retry_time(world, monkeypatch):
    path, _, clock = failed_request(world, monkeypatch, unavailable)
    row = json.loads(path.read_text())
    assert row["status"] == "pending"
    assert row["attempts"] == 1
    assert row["retry_at"] == clock.at + documentation_session.RETRY_DELAYS_S[0]


def test_a_due_request_retries_on_the_timer_and_queues_exactly_one_task(world, monkeypatch):
    path, ledger, clock = failed_request(world, monkeypatch, unavailable)
    monkeypatch.setattr(documentation.runner, "decide", answer())
    documentation_session.retry()
    assert ledger.added == []
    clock.at += documentation_session.RETRY_DELAYS_S[0]
    documentation_session.retry()
    documentation_session.retry()
    assert len(ledger.added) == 1
    row = json.loads(path.read_text())
    assert (row["status"], row["attempts"]) == ("queued", 2)


def test_a_request_past_its_attempt_bound_ends_abandoned_with_a_named_outcome(world, monkeypatch):
    path, ledger, clock = failed_request(world, monkeypatch, answer(0.5))
    calls = []

    def undecided(*args, **kwargs):
        calls.append(1)
        return answer(0.5)(*args, **kwargs)

    monkeypatch.setattr(documentation.runner, "decide", undecided)
    for delay in documentation_session.RETRY_DELAYS_S:
        clock.at += delay
        documentation_session.retry()
    row = json.loads(path.read_text())
    assert row["status"] == "abandoned"
    assert row["outcome"] == (
        f"gave up after {len(documentation_session.RETRY_DELAYS_S)} attempts: classifier undecided"
    )
    assert len(calls) == len(documentation_session.RETRY_DELAYS_S) - 1
    clock.at += documentation_session.RETRY_DELAYS_S[-1]
    documentation_session.retry()
    assert len(calls) == len(documentation_session.RETRY_DELAYS_S) - 1
    assert ledger.added == []


def test_an_abandoned_request_is_not_dispatched_again_at_session_end(world, monkeypatch):
    path, _, clock = failed_request(world, monkeypatch, answer(0.5))
    for delay in documentation_session.RETRY_DELAYS_S:
        clock.at += delay
        documentation_session.retry()
    _, payload, _, jobs = world
    documentation_session.end(payload)
    assert jobs == []


def test_a_failed_worker_records_the_error_as_the_retry_reason(world, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("fixture")

    monkeypatch.setattr(documentation_session.documentation_evidence, "collect", broken)
    path, _, _ = failed_request(world, monkeypatch, answer())
    row = json.loads(path.read_text())
    assert (row["status"], row["attempts"], row["reason"]) == ("pending", 1, "RuntimeError")


@pytest.mark.parametrize("exit_type", [ledger.Unauthenticated, ledger.Missing])
def test_a_session_end_on_a_remote_ledger_defers_the_request_with_its_reason(world, monkeypatch, exit_type):
    def remote(slug, task_id):
        raise exit_type("remote ledger")

    monkeypatch.setattr(world[2], "task", remote)
    path, _, _ = failed_request(world, monkeypatch, answer())
    row = json.loads(path.read_text())
    assert (row["status"], row["attempts"], row["reason"]) == ("pending", 1, exit_type.__name__)


def test_a_session_end_leaves_its_own_worker_the_first_attempt(world, monkeypatch):
    _, payload, ledger, jobs = world
    clock = Clock()
    monkeypatch.setattr(documentation_session, "time", clock)
    monkeypatch.setattr(documentation.runner, "decide", answer())
    documentation_session.end(payload)
    documentation_session.retry()
    assert ledger.added == []
    clock.at += documentation_session.WORKER_OPTIONS["timeout_sec"]
    documentation_session.retry()
    assert len(ledger.added) == 1
    assert jobs[0][0] is documentation_session.process_pending


def test_a_session_end_leaves_an_already_pending_request_to_the_timer(world, monkeypatch):
    path, _, _ = failed_request(world, monkeypatch, unavailable)
    _, payload, _, jobs = world
    before = json.loads(path.read_text())
    documentation_session.end(payload)
    assert jobs == []
    assert json.loads(path.read_text()) == before


def test_a_retry_pass_is_skipped_while_another_holds_the_retry_lock(world, monkeypatch):
    path, ledger, clock = failed_request(world, monkeypatch, unavailable)
    monkeypatch.setattr(documentation.runner, "decide", answer())
    clock.at += documentation_session.RETRY_DELAYS_S[0]
    with (path.parent / documentation_session.RETRY_LOCK).open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        documentation_session.retry()
    assert ledger.added == []
    documentation_session.retry()
    assert len(ledger.added) == 1


def test_the_retry_timer_dispatches_a_detached_worker_only_when_requests_exist(tmp_path, monkeypatch):
    jobs = []
    monkeypatch.setattr(documentation_session, "HOME", tmp_path)
    monkeypatch.setattr(documentation_session, "fork_and_call", lambda fn, **kwargs: jobs.append((fn, kwargs)))
    documentation_session.schedule_retry()
    assert jobs == []
    (tmp_path / "documentation").mkdir()
    documentation_session.schedule_retry()
    assert jobs == [(documentation_session.retry, {"timeout_sec": 180, "task_name": "documentation-retry"})]


def test_retries_are_spaced_from_five_minutes_to_two_hours_behind_a_named_lock():
    assert documentation_session.RETRY_DELAYS_S == (300, 900, 1800, 3600, 7200)
    assert documentation_session.RETRY_LOCK == "retry.lock"


def test_an_exhausted_request_without_a_reason_is_abandoned_as_unknown_and_logged(tmp_path, monkeypatch):
    logged = []
    monkeypatch.setattr(documentation_session, "log", lambda event, data: logged.append((event, data)))
    path = tmp_path / "request.json"
    path.write_text(json.dumps({"session": "s", "swarm": "", "status": "pending", "attempts": 5}))
    documentation_session.process(path, 0.0)
    row = json.loads(path.read_text())
    assert (row["status"], row["outcome"]) == ("abandoned", "gave up after 5 attempts: unknown")
    assert logged == [("documentation request abandoned", {"outcome": row["outcome"], "session": "s"})]


def stored(path, **row):
    path.write_text(json.dumps({"session": path.stem, "swarm": "fixture", "status": "pending", **row}))
    return path


def test_process_leaves_finished_and_not_yet_due_requests_untouched(tmp_path, monkeypatch):
    finished = []
    monkeypatch.setattr(documentation_session, "_finish", lambda path, row: finished.append(path))
    done = stored(tmp_path / "done.json", status="complete")
    early = stored(tmp_path / "early.json", retry_at=100.0)
    before = (done.read_text(), early.read_text())
    documentation_session.process(done)
    documentation_session.process(early, 50.0)
    assert (done.read_text(), early.read_text()) == before
    assert finished == []


def test_process_records_the_attempt_before_the_worker_runs(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(documentation_session, "time", Clock(1000.0))
    monkeypatch.setattr(documentation_session, "_finish", lambda path, row: seen.append(json.loads(path.read_text())))
    documentation_session.process(stored(tmp_path / "request.json"), 1000.0)
    assert [(row["attempts"], row["retry_at"]) for row in seen] == [
        (1, 1000.0 + documentation_session.RETRY_DELAYS_S[0])
    ]


def test_retry_pending_runs_due_requests_oldest_write_first(tmp_path, monkeypatch):
    processed = []
    monkeypatch.setattr(documentation_session, "HOME", tmp_path)
    monkeypatch.setattr(documentation_session, "time", Clock(0.0))
    monkeypatch.setattr(documentation_session, "process", lambda path, now: processed.append((path.name, now)))
    folder = tmp_path / "documentation"
    folder.mkdir()
    older = stored(folder / "b.json")
    stored(folder / "a.json")
    stored(folder / "later.json", retry_at=10.0)
    os.utime(older, ns=(1, 1))
    documentation_session.retry_pending()
    assert processed == [("b.json", 0.0), ("a.json", 0.0)]


def due_requests(tmp_path, monkeypatch, clock, count, process):
    monkeypatch.setattr(documentation_session, "HOME", tmp_path)
    monkeypatch.setattr(documentation_session, "time", clock)
    monkeypatch.setattr(documentation_session, "process", process)
    folder = tmp_path / "documentation"
    folder.mkdir()
    for index in range(count):
        os.utime(stored(folder / f"{index}.json"), ns=(index + 1, index + 1))


def test_the_tick_sweep_runs_every_due_request_past_the_session_end_bound(tmp_path, monkeypatch):
    processed = []
    count = documentation_session.RETRY_LIMIT + 2
    due_requests(tmp_path, monkeypatch, Clock(0.0), count, lambda path, now: processed.append(path.name))
    os.utime(stored(tmp_path / "documentation" / "other.json", swarm="other"), ns=(0, 0))
    documentation_session.retry()
    assert processed == ["other.json", *(f"{index}.json" for index in range(count))]


def test_the_session_end_sweep_keeps_its_bound_and_swarm(tmp_path, monkeypatch):
    processed = []
    count = documentation_session.RETRY_LIMIT + 2
    due_requests(tmp_path, monkeypatch, Clock(0.0), count, lambda path, now=None: processed.append(path.name))
    os.utime(stored(tmp_path / "documentation" / "other.json", swarm="other"), ns=(0, 0))
    documentation_session.process_pending(tmp_path / "documentation" / "0.json")
    assert processed == [f"{index}.json" for index in range(documentation_session.RETRY_LIMIT + 1)]


def test_the_tick_sweep_starts_no_request_once_its_budget_is_spent(tmp_path, monkeypatch):
    clock, processed = Clock(0.0), []

    def slow(path, now):
        processed.append(path.name)
        clock.at += documentation_session.RETRY_BUDGET_S

    due_requests(tmp_path, monkeypatch, clock, 3, slow)
    documentation_session.retry()
    assert processed == ["0.json"]
    slowest_request_s = classifier_settings.MAX_TIMEOUT_S + 60
    assert (
        documentation_session.RETRY_BUDGET_S + slowest_request_s <= documentation_session.RETRY_OPTIONS["timeout_sec"]
    )
