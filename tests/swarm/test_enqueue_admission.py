import importlib
from collections.abc import Iterator
from typing import Any, cast
from unittest.mock import Mock

import pytest

from scripts import ci_requeue
from scripts.swarm import merge_queue, queue_priority, queue_record
from scripts.swarm.store import RedisStore
from tests.swarm.test_merge_queue import swarm_of
from tests.swarm.test_merge_queue_priority import URL, FakeQueue

pytestmark = pytest.mark.feature("enqueue-paths-respect-merge-groups")


@pytest.fixture
def queue(monkeypatch: pytest.MonkeyPatch) -> FakeQueue:
    found = FakeQueue()
    monkeypatch.setattr(merge_queue, "require_green", lambda *args: None)
    monkeypatch.setattr(merge_queue.staged_compatibility, "require", lambda *args: None)
    return found


@pytest.mark.parametrize("count", [0, 1, 2, 3])
def test_ordinary_enqueue_obeys_the_default_limit(queue: FakeQueue, count: int) -> None:
    queue.entries = queue.entries[:count]
    result = merge_queue.operate("queue", URL, queue.run)
    assert bool(result.get("waiting")) == (count >= 2)
    assert result["queued"] == (count < 2)
    assert queue.mutations == ([] if count >= 2 else [("queue", 9)])


def test_an_unread_queue_holds_a_new_enqueue(queue: FakeQueue, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(merge_queue, "building", lambda *args: None)
    result = merge_queue.operate("queue", URL, queue.run)
    assert result["waiting"]
    assert not result["queued"]
    assert queue.mutations == []


@pytest.mark.parametrize("count", [1, 2, 3])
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


def test_existing_priority_restores_only_the_entries_it_removed(queue: FakeQueue) -> None:
    queue.entries = FakeQueue(queued=True).entries
    before = len(queue.entries)
    result = merge_queue.prioritize(URL, run=queue.run)
    assert not result.get("waiting")
    assert len(queue.entries) == before
    assert [entry["pullRequest"]["id"] for entry in queue.entries] == ["P1", "P9", "P2", "P3", "P4"]
    assert queue.mutations == [("dequeue", 4), ("dequeue", 3), ("dequeue", 2), ("queue", 2), ("queue", 3), ("queue", 4)]


@pytest.mark.parametrize("count", [1, 2])
def test_interrupted_priority_retains_held_entries(
    queue: FakeQueue, count: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = cast(RedisStore, swarm_of("master"))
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
def test_ci_sweep_reports_the_real_enqueue_hold(queue: FakeQueue, count: int, monkeypatch: pytest.MonkeyPatch) -> None:
    queue.entries = queue.entries[:count]

    def candidates(repo: str, run: Any) -> Iterator[dict[str, Any]]:
        yield {"url": URL, "number": 9, "createdAt": "2026-12-04"}

    monkeypatch.setattr(ci_requeue, "candidates", candidates)
    rows = list(ci_requeue.sweep("o/r", queue.run, journal=lambda *args: None))
    assert rows[0]["outcome"] == ("waiting" if count == 2 else "queued")
    assert queue.mutations == ([] if count == 2 else [("queue", 9)])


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
