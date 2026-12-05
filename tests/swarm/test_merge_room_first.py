from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts.swarm import ready, waits
from scripts.swarm.store import SwarmError
from tests.swarm.test_cli import env as env
from tests.swarm.test_merge_room import room
from tests.swarm.test_ready import GREEN, NOW, QUEUED, URL, left_queue_green
from tests.swarm.test_ready import merging as merging


def advance(merging: SimpleNamespace, building: int | None, now: int, reread: Mock) -> list[str]:
    return ready.merge_pass(
        ready.Pass(
            merging.store,
            "sw",
            merging.ledger,
            merging.pulls.get,
            reread,
            now,
            merging.queue,
            merging.exits,
            room=room(building),
        ),
        merging.rows,
    )


@pytest.mark.feature("merge-pass-queue-group-limit")
def test_a_full_queue_holds_before_reading_required_checks(
    merging: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    merging.pulls[URL] = GREEN
    reread = Mock(side_effect=merging.pulls.get)
    required = Mock(return_value=True)
    monkeypatch.setattr(waits, "required_green", required)
    assert advance(merging, 2, NOW, reread) == []
    assert merging.rows["t1"]["state"] == "pr"
    assert merging.queued == []
    reread.assert_not_called()
    required.assert_not_called()
    assert merging.exits.calls == []


@pytest.mark.feature("merge-pass-queue-group-limit")
def test_a_full_queue_remembers_a_clean_dropped_head_before_requeue_reads(merging: SimpleNamespace) -> None:
    left_queue_green(merging)
    merging.exits.failures = []
    reread = Mock(side_effect=merging.pulls.get)
    assert advance(merging, 2, NOW + 120_000, reread) == []
    assert advance(merging, 2, NOW + 180_000, reread) == []
    assert merging.exits.calls == [(URL, NOW)]
    assert merging.queued == [("queue", URL)]
    reread.assert_not_called()
    assert advance(merging, 1, NOW + 240_000, reread) == [f"queued {URL} for task t1"]
    assert merging.exits.calls == [(URL, NOW)]
    assert merging.queued == [("queue", URL), ("queue", URL)]
    reread.assert_called_once_with(URL)


@pytest.mark.feature("merge-pass-queue-group-limit")
def test_a_failed_dropped_head_reopens_while_full_without_rereading_after_a_rejected_write(
    merging: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    left_queue_green(merging)
    reread = Mock(side_effect=merging.pulls.get)
    update = merging.ledger.update_task
    monkeypatch.setattr(merging.ledger, "update_task", Mock(return_value=dict(merging.rows["t1"])))
    assert advance(merging, 2, NOW + 120_000, reread) == []
    assert merging.rows["t1"]["state"] == "pr"
    monkeypatch.setattr(merging.ledger, "update_task", update)
    assert advance(merging, 2, NOW + 180_000, reread) == [f"task t1 reopened, {URL} {ready.OWN_RED}"]
    assert merging.rows["t1"]["state"] == "open"
    assert merging.exits.calls == [(URL, NOW)]
    assert merging.queued == [("queue", URL)]
    reread.assert_not_called()


@pytest.mark.feature("merge-pass-queue-group-limit")
def test_a_new_dropped_head_gets_its_own_failure_verdict(merging: SimpleNamespace) -> None:
    left_queue_green(merging)
    merging.exits.failures = []
    reread = Mock(side_effect=merging.pulls.get)
    assert advance(merging, 2, NOW + 120_000, reread) == []
    merging.pulls[URL] = replace(GREEN, head="b" * 40)
    merging.exits.failures = ["failed own group"]
    assert advance(merging, 2, NOW + 180_000, reread) == [f"task t1 reopened, {URL} {ready.OWN_RED}"]
    assert merging.exits.calls == [(URL, NOW), (URL, NOW)]
    reread.assert_not_called()


@pytest.mark.feature("merge-pass-queue-group-limit")
def test_a_new_queue_entry_on_the_same_head_gets_its_own_failure_verdict(merging: SimpleNamespace) -> None:
    left_queue_green(merging)
    merging.exits.failures = []
    reread = Mock(side_effect=merging.pulls.get)
    assert advance(merging, 2, NOW + 120_000, reread) == []
    assert advance(merging, 1, NOW + 180_000, reread) == [f"queued {URL} for task t1"]
    merging.pulls[URL] = QUEUED
    assert advance(merging, 2, NOW + 240_000, reread) == []
    merging.pulls[URL] = GREEN
    merging.exits.failures = ["failed new group"]
    reread.reset_mock()
    assert advance(merging, 2, NOW + 300_000, reread) == [f"task t1 reopened, {URL} {ready.OWN_RED}"]
    assert merging.exits.calls == [(URL, NOW), (URL, NOW + 180_000)]
    reread.assert_not_called()


@pytest.mark.feature("merge-pass-queue-group-limit")
def test_an_incomplete_dropped_head_probe_is_retried_before_a_full_queue_hold(merging: SimpleNamespace) -> None:
    left_queue_green(merging)
    merging.exits.failures = SwarmError("merge group runs are still running")
    reread = Mock(side_effect=merging.pulls.get)
    assert advance(merging, 2, NOW + 120_000, reread) == [
        f"could not read the merge group runs of {URL} for task t1: merge group runs are still running"
    ]
    merging.exits.failures = []
    assert advance(merging, 2, NOW + 180_000, reread) == []
    assert advance(merging, 2, NOW + 240_000, reread) == []
    assert merging.exits.calls == [(URL, NOW), (URL, NOW)]
    assert merging.rows["t1"]["state"] == "pr"
    reread.assert_not_called()
