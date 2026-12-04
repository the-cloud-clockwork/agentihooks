import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock

import pytest

from scripts import ci_queue_retry
from scripts.hive import create_github
from scripts.swarm import ledger_events, merge_queue, queue_admission, queue_priority, ready, stack
from scripts.swarm.store import AgentRecord, RedisStore, SwarmError
from scripts.tick.adapters import github
from scripts.tick.deadline import Deadline
from scripts.tick.ports.source_control import ChangeRef, QueueEntry
from tests.swarm.test_merge_queue import swarm_of
from tests.swarm.test_merge_queue_priority import URL, FakeQueue
from tests.swarm.test_ready import HEAD, NOW, TOP, merging
from tests.swarm.test_ready import URL as READY_URL

_fixtures = (merging,)


@pytest.mark.feature("enqueue-paths-respect-merge-groups")
@pytest.mark.parametrize("base", [None, "dev", "integration"])
@pytest.mark.parametrize("states", [None, [], ["QUEUED", "AWAITING_CHECKS", "MERGEABLE"]])
def test_building_reads_the_requested_pull_and_branch(base: str | None, states: list[str] | None) -> None:
    queue = None if states is None else {"entries": {"nodes": [{"state": state} for state in states]}}
    graph = Mock(return_value={"resource": {"repository": {"mergeQueue": queue}}})
    result = queue_admission.building(graph, URL) if base is None else queue_admission.building(graph, URL, base)
    assert result == (0 if not states else 2)
    query, variables = graph.call_args.args
    assert "$url: URI!" in query
    assert variables == ({"url": URL, "base": base} if base == "integration" else {"url": URL})
    if base == "integration":
        assert "$base: String!" in query
        assert "branch: $base" in query
        assert 'branch: "dev"' not in query
        assert "XX" not in query
    else:
        assert 'branch: "dev"' in query
        assert "$base" not in query


@pytest.mark.feature("enqueue-paths-respect-merge-groups")
@pytest.mark.parametrize("count", [None, 2, 3])
def test_a_hold_reports_the_count_and_limit_without_a_mutation(count: int | None) -> None:
    mutation = Mock()
    with queue_admission.using(2):
        result = queue_admission.enqueue(lambda: count, mutation)
    assert result == {
        "waiting": (
            "merge queue building count is unreadable"
            if count is None
            else f"merge queue builds {count} entries against the limit of 2"
        ),
        "building": count,
        "limit": 2,
    }
    mutation.assert_not_called()


@pytest.mark.feature("enqueue-paths-respect-merge-groups")
@pytest.mark.parametrize("state,queued", [("CLOSED", False), ("OPEN", True)])
def test_retry_leaves_a_closed_or_already_queued_pull_alone(
    state: str, queued: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    pull = Mock(return_value={"state": state, "isInMergeQueue": queued})
    api = Mock(side_effect=AssertionError("no enqueue for this pull"))
    monkeypatch.setattr(ci_queue_retry, "pull_state", pull)
    monkeypatch.setattr(ci_queue_retry, "_api", api)
    assert ci_queue_retry.enqueue("o/r", 9, "head9") == {"queued": queued}
    pull.assert_called_once_with("o/r", 9)
    api.assert_not_called()


@pytest.mark.feature("enqueue-paths-respect-merge-groups")
def test_retry_leaves_a_moved_head_for_its_new_checks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        ci_queue_retry,
        "pull_state",
        Mock(
            return_value={"state": "OPEN", "isInMergeQueue": False, "commits": {"nodes": [{"commit": {"oid": "new"}}]}}
        ),
    )
    api = Mock(side_effect=AssertionError("no enqueue for a moved head"))
    monkeypatch.setattr(ci_queue_retry, "_api", api)
    assert ci_queue_retry.enqueue("o/r", 9, "old") == {"waiting": "pull request head moved"}
    api.assert_not_called()


@pytest.mark.feature("enqueue-paths-respect-merge-groups")
def test_retry_sends_the_url_and_expected_head_to_github(monkeypatch: pytest.MonkeyPatch) -> None:
    pull = Mock(
        return_value={
            "id": "P9",
            "state": "OPEN",
            "isInMergeQueue": False,
            "commits": {"nodes": [{"commit": {"oid": "head9"}}]},
        }
    )
    calls: list[dict[str, str]] = []

    def api(*args: str) -> str:
        assert args[0] == "graphql"
        assert args[1::2] == ("-f",) * (len(args) // 2)
        fields = dict(value.split("=", 1) for value in args[2::2])
        query = fields.pop("query")
        calls.append(fields)
        if "entries(" in query:
            assert fields == {"url": URL}
            data = {"resource": {"repository": {"mergeQueue": None}}}
        else:
            assert "mutation($id: ID!, $head: GitObjectID!)" in query
            assert "enqueuePullRequest(input: {pullRequestId: $id, expectedHeadOid: $head})" in query
            assert fields == {"id": "P9", "head": "head9"}
            data = {"enqueuePullRequest": {"mergeQueueEntry": {"id": "E9"}}}
        return json.dumps({"data": data})

    monkeypatch.setattr(ci_queue_retry, "pull_state", pull)
    monkeypatch.setattr(ci_queue_retry, "_api", api)
    assert ci_queue_retry.enqueue("o/r", 9, "head9") == {"enqueuePullRequest": {"mergeQueueEntry": {"id": "E9"}}}
    pull.assert_called_once_with("o/r", 9)
    assert calls == [{"url": URL}, {"id": "P9", "head": "head9"}]


@pytest.mark.feature("enqueue-paths-respect-merge-groups")
def test_retry_command_prints_the_shared_enqueue_result(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    enqueue = Mock(return_value={"waiting": "full", "building": 2, "limit": 2})
    monkeypatch.setattr(ci_queue_retry, "enqueue", enqueue)
    assert ci_queue_retry.main(["--repo", "o/r", "--pull", "9", "--head", "head9", "--enqueue"]) == 0
    enqueue.assert_called_once_with("o/r", 9, "head9")
    assert json.loads(capsys.readouterr().out) == {"waiting": "full", "building": 2, "limit": 2}


@pytest.mark.feature("enqueue-paths-respect-merge-groups")
@pytest.mark.parametrize("source", [["--run-id", "1", "--head", "head9"], ["--pull", "9"]])
def test_retry_command_requires_a_pull_and_head(source: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        ci_queue_retry.main(["--repo", "o/r", "--enqueue", *source])
    assert exc.value.code == 2
    assert "error: --enqueue requires --pull and --head\n" in capsys.readouterr().err


@pytest.mark.feature("enqueue-paths-respect-merge-groups")
def test_hive_reads_room_using_its_runner_and_pull_url(monkeypatch: pytest.MonkeyPatch) -> None:
    run = Mock()
    calls: list[dict[str, str]] = []

    def gh(actual: Any, argv: list[str], **kwargs: Any) -> str:
        assert actual is run
        assert argv[:2] == ["api", "graphql"]
        stop = argv.index("--jq") if "--jq" in argv else len(argv)
        assert argv[2:stop:2] == ["-f"] * ((stop - 2) // 2)
        fields = dict(value.split("=", 1) for value in argv[3:stop:2])
        query = fields.pop("query")
        calls.append(fields)
        if query == create_github.PULL:
            assert fields == {"url": URL}
            assert argv[stop:] == ["--jq", ".data.resource"]
            return json.dumps({"id": "P9", "headRefOid": "head9", "mergeQueueEntry": None, "baseRefName": "dev"})
        if "entries(" in query:
            assert fields == {"url": URL}
            assert argv[stop:] == ["--jq", ".data"]
            return json.dumps({"resource": {"repository": {"mergeQueue": None}}})
        assert query == create_github.ENQUEUE
        assert fields == {"id": "P9", "head": "head9"}
        return "{}"

    monkeypatch.setattr(create_github, "gh", gh)
    assert create_github.enqueue(run, URL) is None
    assert calls == [{"url": URL}, {"url": URL}, {"id": "P9", "head": "head9"}]


@pytest.mark.feature("enqueue-paths-respect-merge-groups")
def test_tick_room_read_keeps_the_pull_url_and_deadline(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    provider = github.GitHubSourceControl("o/r", tmp_path, "dev")
    deadline = Deadline.after(10)
    calls: list[dict[str, Any]] = []

    def graph(self: Any, query: str, values: dict[str, Any], actual: Deadline) -> dict[str, Any]:
        assert self is provider
        assert actual is deadline
        calls.append(values)
        if query == github._PULL:
            return {"repository": {"mergeQueue": {"id": "Q"}, "pullRequest": {"id": "P9", "headRefOid": "head9"}}}
        if "entries(" in query:
            assert values == {"url": URL}
            return {"resource": {"repository": {"mergeQueue": None}}}
        assert values == {"id": "P9", "head": "head9"}
        return {"enqueuePullRequest": {"mergeQueueEntry": {"position": 1}}}

    monkeypatch.setattr(github.GitHubSourceControl, "_graphql", graph)
    reference = ChangeRef("o/r", 9)
    assert provider.enqueue(reference, deadline=deadline) == QueueEntry(reference, 1)
    assert len(calls) == 3


@pytest.mark.feature("enqueue-paths-respect-merge-groups")
def test_priority_reports_a_full_queue_without_displacing(monkeypatch: pytest.MonkeyPatch) -> None:
    queue = FakeQueue()
    monkeypatch.setattr(merge_queue, "require_green", lambda *args: None)
    monkeypatch.setattr(merge_queue.staged_compatibility, "require", lambda *args: None)
    assert merge_queue.prioritize(URL, run=queue.run) == {
        "url": URL,
        "displaced": [],
        "errors": [],
        "waiting": "merge queue builds 3 entries against the limit of 2",
        "building": 3,
        "limit": 2,
    }
    assert queue.mutations == []


@pytest.mark.feature("enqueue-paths-respect-merge-groups")
def test_priority_restores_displaced_entries_if_room_fills_before_enqueue(monkeypatch: pytest.MonkeyPatch) -> None:
    queue = FakeQueue()
    before = list(queue.entries)
    monkeypatch.setattr(merge_queue, "require_green", lambda *args: None)
    monkeypatch.setattr(merge_queue.staged_compatibility, "require", lambda *args: None)
    monkeypatch.setattr(merge_queue, "building", Mock(side_effect=[0, 2]))
    result = merge_queue.prioritize(URL, run=queue.run)
    assert result["errors"] == ["merge queue builds 2 entries against the limit of 2"]
    assert queue.entries == before
    assert ("queue", 9) not in queue.mutations


@pytest.mark.feature("enqueue-paths-respect-merge-groups")
def test_priority_apply_uses_the_swarms_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    store = cast(RedisStore, swarm_of("master"))
    config = Mock(return_value=SimpleNamespace(merge_groups=2))
    monkeypatch.setattr(store, "config", config)
    monkeypatch.setattr(queue_priority, "reorder", lambda *args, **kwargs: queue_admission.held(lambda: 2))
    result = queue_priority.apply(store, "sw", URL, "master", [], Mock())
    assert result["building"] == 2 and result["limit"] == 2
    config.assert_called_once_with("sw")


@pytest.mark.feature("enqueue-paths-respect-merge-groups")
def test_interrupted_recovery_checks_every_displaced_pull_while_held(monkeypatch: pytest.MonkeyPatch) -> None:
    store = cast(RedisStore, swarm_of("master"))
    config = Mock(return_value=SimpleNamespace(merge_groups=2))
    monkeypatch.setattr(store, "config", config)
    queue = FakeQueue()
    displaced = queue_priority.Displaced(store, "sw")
    urls = [URL, URL[:-1] + "8"]
    for number, url in zip([9, 8], urls, strict=True):
        displaced.add({"id": f"P{number}", "url": url, "headRefOid": f"head{number}"})
    original = merge_queue.graphql
    monkeypatch.setattr(merge_queue, "graphql", lambda query, values, run: original(query, values, queue.run))
    monkeypatch.setattr(merge_queue, "building", Mock(return_value=2))
    monkeypatch.setattr(merge_queue.staged_compatibility, "require", lambda *args: None)
    actions = queue_priority.requeue(store, "sw", [])
    assert len(actions) == 2 and all("waiting to requeue" in action for action in actions)
    assert {pull["url"] for pull in displaced.pulls()} == set(urls)
    assert queue.mutations == []
    assert config.call_count == 2
    config.assert_called_with("sw")


@pytest.mark.feature("enqueue-paths-respect-merge-groups")
@pytest.mark.parametrize("building", [None, 3])
def test_merge_pass_preserves_a_late_hold_and_its_diagnostic(
    merging: SimpleNamespace, building: int | None, capsys: pytest.CaptureFixture[str]
) -> None:
    row = merging.rows["t1"]
    found = ready.record(merging.store, "sw", "t1")
    assert found is not None
    original = dict(found)

    def queue(*args: Any, **kwargs: Any) -> dict[str, Any]:
        assert queue_admission.LIMIT.get() == 3
        return {"waiting": "late hold", "building": building, "limit": 3}

    room = ready.Room(3, read=lambda url: 0)
    run = ready.Pass(merging.store, "sw", merging.ledger, Mock(), Mock(), NOW, queue, journal=Mock(), room=room)
    assert ready._queue(run, row, found) == []
    assert room.entries == {READY_URL.rpartition("/pull/")[0]: 0}
    assert ready.record(merging.store, "sw", "t1") == original
    assert row["awaiting"] == "merge"
    reason = ready.QUEUE_UNREAD if building is None else ready.FULL.format(building=3, limit=3)
    assert capsys.readouterr().err == ready.HELD.format(slug="sw", task="t1", url=READY_URL, reason=reason) + "\n"


@pytest.mark.feature("enqueue-paths-respect-merge-groups")
def test_a_held_worker_preserves_the_matching_checkout_and_release_boundary(
    merging: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = AgentRecord(name=merging.rows["t1"]["claimed_by"], lane="eng", task="t1")
    release = Mock()
    ledger = Mock(return_value=merging.ledger)
    monkeypatch.setattr(stack, "worktree", Mock(side_effect=SwarmError("primary checkout")))
    monkeypatch.setattr(ready, "release", release)
    ready.queue_hold(merging.store, "sw", agent, READY_URL, {"waiting": "full", "head": HEAD}, ledger, lambda: NOW)
    release.assert_called_once_with(
        merging.store,
        "sw",
        "t1",
        {
            "url": READY_URL,
            "head": HEAD,
            "worktree": TOP,
            "agent": agent.name,
            "at": NOW,
            "on": {"kind": "checks", "target": READY_URL, "head": HEAD},
        },
        merging.ledger,
        agent.name,
        ledger_events.view,
    )
