import argparse
import importlib
import json
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock

import pytest

from scripts import ci_queue_retry, ci_requeue
from scripts.hive import create_github
from scripts.review import gate as review
from scripts.swarm import cli, merge_queue, queue_priority, queue_record
from scripts.swarm.store import RedisStore
from scripts.tick.adapters import github
from scripts.tick.deadline import Deadline
from scripts.tick.ports.source_control import ChangeRef, QueueEntry
from tests.swarm.test_merge_queue import swarm_of
from tests.swarm.test_merge_queue_priority import URL, FakeQueue


@pytest.fixture
def queue(monkeypatch: pytest.MonkeyPatch) -> FakeQueue:
    found = FakeQueue()
    monkeypatch.setattr(merge_queue, "require_green", lambda *args: None)
    monkeypatch.setattr(merge_queue.staged_compatibility, "require", lambda *args: None)
    return found


@pytest.mark.parametrize("count", [0, 1, 2, 3])
@pytest.mark.feature("enqueue-paths-respect-merge-groups")
def test_ordinary_enqueue_obeys_the_default_limit(queue: FakeQueue, count: int) -> None:
    queue.entries = queue.entries[:count]
    result = merge_queue.operate("queue", URL, queue.run)
    assert bool(result.get("waiting")) == (count >= 2)
    assert result["queued"] == (count < 2)
    assert queue.mutations == ([] if count >= 2 else [("queue", 9)])


@pytest.mark.feature("enqueue-paths-respect-merge-groups")
def test_an_unread_queue_holds_a_new_enqueue(queue: FakeQueue, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(merge_queue, "building", lambda *args: None)
    result = merge_queue.operate("queue", URL, queue.run)
    assert result["waiting"]
    assert not result["queued"]
    assert queue.mutations == []


@pytest.mark.parametrize("count", [1, 2, 3])
@pytest.mark.feature("enqueue-paths-respect-merge-groups")
def test_new_priority_checks_room_before_displacing(queue: FakeQueue, count: int) -> None:
    queue.entries = queue.entries[:count]
    original = list(queue.entries)
    result = merge_queue.prioritize(URL, run=queue.run)
    assert bool(result.get("waiting")) == (count >= 2)
    if count >= 2:
        assert queue.entries == original
        assert queue.mutations == []
    else:
        assert queue.mutations == [("queue", 9)]


@pytest.mark.feature("enqueue-paths-respect-merge-groups")
def test_existing_priority_restores_only_the_entries_it_removed(queue: FakeQueue) -> None:
    queue.entries = FakeQueue(queued=True).entries
    before = len(queue.entries)
    result = merge_queue.prioritize(URL, run=queue.run)
    assert not result.get("waiting")
    assert len(queue.entries) == before
    assert [entry["pullRequest"]["id"] for entry in queue.entries] == ["P1", "P9", "P2", "P3", "P4"]
    assert queue.mutations == [("dequeue", 4), ("dequeue", 3), ("dequeue", 2), ("queue", 2), ("queue", 3), ("queue", 4)]


@pytest.mark.parametrize("count", [1, 2])
@pytest.mark.feature("enqueue-paths-respect-merge-groups")
def test_interrupted_priority_retains_held_entries(
    queue: FakeQueue, count: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = cast(RedisStore, swarm_of("master"))
    monkeypatch.setattr(store, "config", lambda slug: SimpleNamespace(merge_groups=2))
    queue.entries = queue.entries[:count]
    displaced = queue_priority.Displaced(store, "sw")
    displaced.add({"id": "P9", "url": URL, "headRefOid": "head9"})
    graph = merge_queue.graphql
    monkeypatch.setattr(merge_queue, "graphql", lambda query, variables, run: graph(query, variables, queue.run))
    monkeypatch.setattr(queue_record.Journal, "write", lambda *args, **kwargs: None)
    actions = queue_priority.requeue(store, "sw", [])
    assert bool(displaced.pulls()) == (count == 2)
    assert queue.mutations == ([] if count == 2 else [("queue", 9)])
    assert ("waiting" in " ".join(actions)) == (count == 2)


@pytest.mark.parametrize("count", [1, 2])
@pytest.mark.feature("enqueue-paths-respect-merge-groups")
def test_ci_sweep_reports_the_real_enqueue_hold(queue: FakeQueue, count: int, monkeypatch: pytest.MonkeyPatch) -> None:
    queue.entries = queue.entries[:count]

    def candidates(repo: str, run: Any) -> Iterator[dict[str, Any]]:
        yield {"url": URL, "number": 9, "createdAt": "2026-12-04"}

    monkeypatch.setattr(ci_requeue, "candidates", candidates)
    rows = list(ci_requeue.sweep("o/r", queue.run, journal=lambda *args: None))
    assert rows[0]["outcome"] == ("waiting" if count == 2 else "queued")
    assert queue.mutations == ([] if count == 2 else [("queue", 9)])


@pytest.mark.feature("enqueue-paths-respect-merge-groups")
def test_zero_limit_skips_the_read_and_scoped_limits_restore() -> None:
    admission = importlib.import_module("scripts.swarm.queue_admission")
    read, mutate = Mock(return_value=4), Mock(return_value={"queued": True})
    with admission.using(0):
        assert admission.enqueue(read, mutate) == {"queued": True}
    read.assert_not_called()
    with admission.using(5):
        assert admission.enqueue(read, mutate) == {"queued": True}
    assert admission.enqueue(read, mutate)["waiting"]
    assert mutate.call_count == 2


@pytest.mark.parametrize("count", [1, 2])
@pytest.mark.feature("enqueue-paths-respect-merge-groups")
def test_cli_queue_obeys_configured_room(
    queue: FakeQueue, count: int, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    queue.entries = queue.entries[:count]
    store = SimpleNamespace(config=lambda slug: SimpleNamespace(merge_groups=2))
    graph = merge_queue.graphql
    monkeypatch.setattr(merge_queue, "graphql", lambda query, variables, run: graph(query, variables, queue.run))
    monkeypatch.setattr(cli, "_hotfix_master", lambda *args: True)
    monkeypatch.setattr(cli, "_me", lambda *args: None)
    monkeypatch.setattr(cli.master_queue, "route", lambda *args: None)
    monkeypatch.setattr(review, "queue_admit", lambda *args: None)
    monkeypatch.setattr(queue_record, "Journal", lambda *args, **kwargs: None)
    monkeypatch.setattr(queue_priority, "automatic", lambda *args: {})
    cli.cmd_merge(store, argparse.Namespace(action="queue", slug="sw", url=URL))
    result = json.loads(capsys.readouterr().out)
    assert bool(result.get("waiting")) == (count == 2)
    assert queue.mutations == ([] if count == 2 else [("queue", 9)])


@pytest.mark.parametrize(
    ("hotfix", "route", "context"),
    [
        (True, None, {"swarm": "sw", "exempt": "hotfix"}),
        (True, {"task": "t1"}, {"swarm": "sw", "task": "t1"}),
        (False, None, None),
    ],
)
@pytest.mark.feature("delivery-queue-admission")
def test_only_the_master_hotfix_queue_carries_the_hotfix_exemption(
    hotfix: bool,
    route: dict[str, str] | None,
    context: dict[str, str] | None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    contexts: list[dict[str, str] | None] = []

    def journal(url: str, context: dict[str, str] | None = None) -> None:
        contexts.append(context)

    store = SimpleNamespace(config=lambda slug: SimpleNamespace(merge_groups=2))
    monkeypatch.setattr(merge_queue, "operate", lambda action, url, **kwargs: {"url": url, "queued": True})
    monkeypatch.setattr(cli, "_hotfix_master", lambda *args: hotfix)
    monkeypatch.setattr(cli, "_me", lambda *args: SimpleNamespace(lane=cli.expert_launch.LANE))
    monkeypatch.setattr(cli.master_queue, "route", lambda *args: route)
    monkeypatch.setattr(cli.ready, "queue_hold", lambda *args: None)
    monkeypatch.setattr(queue_record, "Journal", journal)
    cli.cmd_merge(store, argparse.Namespace(action="queue", slug="sw", url=URL))
    assert contexts == [context]
    assert json.loads(capsys.readouterr().out)["queued"]


@pytest.mark.parametrize("count", [1, 2])
@pytest.mark.parametrize("base", ["dev", "integration"])
@pytest.mark.feature("enqueue-paths-respect-merge-groups")
def test_tick_enqueue_waits_without_claiming_an_entry(
    count: int, base: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    written: list[dict[str, Any]] = []

    def graph(self: Any, query: str, variables: dict[str, Any], deadline: Deadline) -> dict[str, Any]:
        deadline.live()
        if query == github._PULL:
            return {"repository": {"mergeQueue": {"id": "Q"}, "pullRequest": {"id": "P9", "headRefOid": "head9"}}}
        if "entries(" in query:
            assert variables.get("base", "dev") == base
            return {"resource": {"repository": {"mergeQueue": {"entries": {"nodes": [{"state": "QUEUED"}] * count}}}}}
        written.append(variables)
        return {"enqueuePullRequest": {"mergeQueueEntry": {"position": 2}}}

    monkeypatch.setattr(github.GitHubSourceControl, "_graphql", graph)
    provider = github.GitHubSourceControl("o/r", tmp_path, base)
    reference = ChangeRef("o/r", 9)
    if count == 2:
        with pytest.raises(RuntimeError, match="waiting"):
            provider.enqueue(reference, deadline=Deadline.after(10))
    else:
        assert provider.enqueue(reference, deadline=Deadline.after(10)) == QueueEntry(reference, 2)
    assert written == ([] if count == 2 else [{"id": "P9", "head": "head9"}])


@pytest.mark.parametrize("count", [1, 2])
@pytest.mark.parametrize("base", ["dev", "integration"])
@pytest.mark.feature("enqueue-paths-respect-merge-groups")
def test_hive_enqueue_reports_the_hold(count: int, base: str, monkeypatch: pytest.MonkeyPatch) -> None:
    written: list[list[str]] = []

    def gh(run: Any, argv: list[str], **kwargs: Any) -> str:
        query = next(word[6:] for word in argv if word.startswith("query="))
        if query == create_github.PULL:
            return json.dumps({"id": "P9", "headRefOid": "head9", "mergeQueueEntry": None, "baseRefName": base})
        if "entries(" in query:
            values = dict(word.split("=", 1) for word in argv if "=" in word)
            assert values.get("base", "dev") == base
            return json.dumps(
                {"resource": {"repository": {"mergeQueue": {"entries": {"nodes": [{"state": "QUEUED"}] * count}}}}}
            )
        written.append(argv)
        return "{}"

    monkeypatch.setattr(create_github, "gh", gh)
    if count == 2:
        with pytest.raises(create_github.auth.HiveError, match="waiting"):
            create_github.enqueue(Mock(), URL)
    else:
        create_github.enqueue(Mock(), URL)
    assert len(written) == (0 if count == 2 else 1)


@pytest.mark.parametrize("count", [1, 2])
@pytest.mark.feature("enqueue-paths-respect-merge-groups")
def test_ci_retry_enqueue_obeys_the_common_hold(count: int, monkeypatch: pytest.MonkeyPatch) -> None:
    written: list[tuple[str, ...]] = []
    monkeypatch.setattr(
        ci_queue_retry,
        "pull_state",
        lambda *args: {
            "id": "P9",
            "state": "OPEN",
            "isInMergeQueue": False,
            "commits": {"nodes": [{"commit": {"oid": "head9"}}]},
        },
    )

    def api(*args: str) -> str:
        query = next(word[6:] for word in args if word.startswith("query="))
        if "entries(" in query:
            return json.dumps(
                {
                    "data": {
                        "resource": {
                            "repository": {"mergeQueue": {"entries": {"nodes": [{"state": "QUEUED"}] * count}}}
                        }
                    }
                }
            )
        written.append(args)
        return json.dumps({"data": {"enqueuePullRequest": {"mergeQueueEntry": {"id": "E9"}}}})

    monkeypatch.setattr(ci_queue_retry, "_api", api)
    result = getattr(ci_queue_retry, "enqueue")("o/r", 9, "head9")
    assert bool(result.get("waiting")) == (count == 2)
    assert len(written) == (0 if count == 2 else 1)
