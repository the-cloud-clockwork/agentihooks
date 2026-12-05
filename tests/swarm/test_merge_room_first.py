"""The merge pass checks the dev merge queue's room before a ready task's costly GitHub reads: a full queue holds a green
checks wait without its fresh read or required checks read, and the merge group runs of a pull request dropped from the
queue are read once per dropped head and queue entry, so a failed head still reopens at once and a clean one waits for
room without being read again."""

from types import SimpleNamespace
from typing import Any

import pytest

from scripts.swarm import ready, waits
from scripts.swarm.ledger_events import PullRequest
from scripts.swarm.store import AgentRecord, SwarmError
from tests.swarm.test_merge_room import FULL, passing, room
from tests.swarm.test_ready import (
    AGENT,
    GREEN,
    HEAD,
    HOLD,
    NOW,
    QUEUED,
    RED,
    URL,
    _holds,
    left_queue_green,
    merging,
)

_fixtures = merging
MINUTE = 60_000
MOVED = PullRequest("OPEN", None, 1, False, True, head="b" * 40)


def required_reads(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """Record every required checks read the pass makes, each answering green."""
    seen: list[tuple[str, str]] = []

    def required_green(target: str, head: str) -> bool:
        seen.append((target, head))
        return True

    monkeypatch.setattr(waits, "required_green", required_green)
    return seen


def counted(merging: SimpleNamespace, limit: Any, now: int, fresh: list[str]) -> list[str]:
    """One merge pass with the room ``limit`` whose fresh pull request reads are recorded in ``fresh``."""

    def reread(url: str) -> PullRequest | None:
        fresh.append(url)
        return merging.pulls.get(url)

    run = ready.Pass(
        merging.store, "sw", merging.ledger, merging.pulls.get, reread, now, merging.queue, merging.exits, room=limit
    )
    return ready.merge_pass(run, merging.rows)


@pytest.mark.feature("merge-pass-room-first")
def test_a_full_queue_holds_a_green_checks_wait_without_its_fresh_or_required_checks_reads(
    merging: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    required = required_reads(monkeypatch)
    fresh: list[str] = []
    merging.pulls[URL] = GREEN
    for minutes in (0, 1, 2):
        assert counted(merging, room(2), NOW + minutes * MINUTE, fresh) == []
    assert fresh == [] and required == [] and merging.queued == []
    assert _holds(capsys) == [HOLD + FULL.format(building=2)] * 3
    assert merging.ledger.comments == [("t1", ready.ROOMLESS.format(url=URL, building=2), "notice")]
    assert counted(merging, room(1), NOW + 3 * MINUTE, fresh) == [f"queued {URL} for task t1"]
    assert fresh == [URL] and required == [(URL, HEAD)] and merging.queued == [("queue", URL)]


@pytest.mark.feature("merge-pass-room-first")
def test_a_red_checks_wait_reopens_while_the_queue_is_full(merging: SimpleNamespace) -> None:
    reads: list[str] = []
    merging.pulls[URL] = RED
    assert passing(merging, room(2, reads)) == [f"task t1 reopened, {URL} has red checks"]
    assert reads == [] and merging.queued == [] and merging.rows["t1"]["state"] == "open"


@pytest.mark.feature("merge-pass-room-first")
def test_a_full_queue_reads_a_clean_dropped_head_once_and_queues_it_when_room_opens(
    merging: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    left_queue_green(merging)
    merging.exits.failures = []
    _holds(capsys)
    for minutes in (2, 3, 4):
        assert passing(merging, room(2), NOW + minutes * MINUTE) == []
    assert merging.exits.calls == [(URL, NOW)]
    assert _holds(capsys) == [HOLD + FULL.format(building=2)] * 3
    assert passing(merging, room(1), NOW + 5 * MINUTE) == [f"queued {URL} for task t1"]
    assert merging.exits.calls == [(URL, NOW)] and merging.queued == [("queue", URL)] * 2
    found = ready.record(merging.store, "sw", "t1")
    assert found is not None and found["requeues"] == 1 and found["queued_at"] == NOW + 5 * MINUTE


@pytest.mark.feature("merge-pass-room-first")
def test_a_failed_dropped_head_reopens_on_its_first_pass_while_the_queue_is_full(merging: SimpleNamespace) -> None:
    left_queue_green(merging)
    reads: list[str] = []
    assert passing(merging, room(2, reads), NOW + 2 * MINUTE) == [f"task t1 reopened, {URL} {ready.OWN_RED}"]
    assert merging.exits.calls == [(URL, NOW)] and reads == []
    assert merging.queued == [("queue", URL)] and merging.rows["t1"]["state"] == "open"


@pytest.mark.feature("merge-pass-room-first")
def test_a_failed_dropped_head_is_read_once_and_reopens_once_its_owner_leaves(
    merging: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    left_queue_green(merging)
    _holds(capsys)
    merging.store.put_agent("sw", AgentRecord(AGENT, "eng", "t1", state="working"))
    assert passing(merging, room(2), NOW + 2 * MINUTE) == []
    assert _holds(capsys) == [HOLD + ready.OWNED]
    assert merging.rows["t1"]["state"] == "pr"
    merging.store.put_agent("sw", AgentRecord(AGENT, "eng", "t1", state="finished"))
    assert passing(merging, room(2), NOW + 3 * MINUTE) == [f"task t1 reopened, {URL} {ready.OWN_RED}"]
    assert merging.exits.calls == [(URL, NOW)]
    assert merging.queued == [("queue", URL)] and merging.rows["t1"]["state"] == "open"


@pytest.mark.feature("merge-pass-room-first")
def test_a_dropped_pull_request_with_a_new_head_has_its_merge_group_runs_read_again(merging: SimpleNamespace) -> None:
    left_queue_green(merging)
    merging.exits.failures = []
    assert passing(merging, room(2), NOW + 2 * MINUTE) == []
    merging.pulls[URL] = MOVED
    for minutes in (3, 4):
        assert passing(merging, room(2), NOW + minutes * MINUTE) == []
    assert merging.exits.calls == [(URL, NOW)] * 2 and merging.queued == [("queue", URL)]


@pytest.mark.feature("merge-pass-room-first")
def test_a_pull_request_dropped_again_after_its_requeue_has_its_merge_group_runs_read_again(
    merging: SimpleNamespace,
) -> None:
    left_queue_green(merging)
    merging.exits.failures = []
    assert passing(merging, room(1), NOW + 2 * MINUTE) == [f"queued {URL} for task t1"]
    merging.pulls[URL] = QUEUED
    assert passing(merging, room(1), NOW + 3 * MINUTE) == []
    merging.pulls[URL] = GREEN
    for minutes in (4, 5):
        assert passing(merging, room(2), NOW + minutes * MINUTE) == []
    assert merging.exits.calls == [(URL, NOW), (URL, NOW + 2 * MINUTE)]
    assert merging.queued == [("queue", URL)] * 2


@pytest.mark.feature("merge-pass-room-first")
def test_an_unfinished_merge_group_read_is_read_again_on_the_next_pass(merging: SimpleNamespace) -> None:
    left_queue_green(merging)
    merging.exits.failures = SwarmError("merge group runs still running: a run")
    assert passing(merging, room(2), NOW + 2 * MINUTE) == [
        f"could not read the merge group runs of {URL} for task t1: merge group runs still running: a run"
    ]
    merging.exits.failures = []
    for minutes in (3, 4):
        assert passing(merging, room(2), NOW + minutes * MINUTE) == []
    assert merging.exits.calls == [(URL, NOW)] * 2 and merging.rows["t1"]["state"] == "pr"


@pytest.mark.feature("merge-pass-room-first")
def test_an_incomplete_merge_group_listing_is_not_kept_and_is_read_again_while_its_owner_works(
    merging: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    left_queue_green(merging)
    _holds(capsys)
    merging.store.put_agent("sw", AgentRecord(AGENT, "eng", "t1", state="working"))
    merging.exits.failures = None
    assert passing(merging, room(2), NOW + 2 * MINUTE) == []
    assert _holds(capsys) == [HOLD + ready.OWNED]
    merging.exits.failures = []
    assert passing(merging, room(2), NOW + 3 * MINUTE) == []
    assert _holds(capsys) == [HOLD + FULL.format(building=2)]
    assert merging.exits.calls == [(URL, NOW)] * 2 and merging.rows["t1"]["state"] == "pr"
