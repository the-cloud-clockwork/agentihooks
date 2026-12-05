"""The swarm's building merge group limit: the merge pass queues a green released pull request only while the dev merge
queue builds fewer groups than the swarm allows, urgent and focused tasks first, then the longest released, and a held
task is told once per hold without the hold counting toward its green stall."""

from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.swarm import merge_queue, queue_priority, ready
from scripts.swarm.ledger_client import LedgerUnreachable
from scripts.swarm.store import RedisStore, SwarmConfig, SwarmError
from tests.swarm.test_cli import env as env
from tests.swarm.test_cli import run
from tests.swarm.test_ready import (
    GREEN,
    HEAD,
    HOLD,
    NOW,
    STALLED,
    TOP,
    URL,
    Ledger,
    _holds,
    dequeued_transient,
    left_queue_green,
    merging,
)

_fixtures = merging
OTHER = "https://github.com/o/r/pull/8"
PEER = "engineer@a1b2c3-0002"
FULL = "the merge queue holds {building} entries building or waiting and this swarm allows 2"
STATES = ["AWAITING_CHECKS", "QUEUED", "MERGEABLE", "UNMERGEABLE", "LOCKED", "AWAITING_CHECKS", "MERGEABLE"]


class Covered(Ledger):
    """The ready test ledger answering each covering freeze read with nothing, or refusing the reads of ``refused``."""

    def __init__(
        self, rows: dict[str, dict[str, Any]], refused: tuple[str, ...] = (), error: Exception | None = None
    ) -> None:
        super().__init__(rows)
        self.refused = refused
        self.error = OSError("ledger offline") if error is None else error

    def freezes_covering(self, slug: str, task_id: str) -> list[dict[str, Any]]:
        assert slug == "sw"
        if task_id in self.refused:
            raise self.error
        return []


def released(merging: SimpleNamespace, at: int, url: str = OTHER, **fields: Any) -> None:
    """Release task t3 with a green pull request ``url`` of its own at ``at``, beside the fixture's t1."""
    merging.rows["t3"] = {"id": "t3", "state": "pr", "claimed_by": PEER, "pr_url": url, "awaiting": "merge", **fields}
    ready.save(merging.store, "sw", "t3", ready.held_record(url, HEAD, TOP, PEER, at))
    merging.pulls[url] = GREEN
    merging.pulls[URL] = GREEN


def room(building: int | None, reads: list[str] | None = None) -> Any:
    """A room under a limit of two whose queue read answers ``building`` and records the url it reads through."""
    seen = [] if reads is None else reads
    return ready.Room(2, lambda url: seen.append(url) or building)


def passing(merging: SimpleNamespace, limit: Any, now: int = NOW, ledger: Any = None) -> list[str]:
    """One merge pass over the fixture's rows with the room ``limit``."""
    run = ready.Pass(
        merging.store,
        "sw",
        merging.ledger if ledger is None else ledger,
        merging.pulls.get,
        merging.pulls.get,
        now,
        merging.queue,
        merging.exits,
        room=limit,
    )
    return ready.merge_pass(run, merging.rows)


def answering(
    monkeypatch: pytest.MonkeyPatch, answer: Any, seen: list[tuple[str, dict[str, str], Callable[..., Any]]]
) -> None:
    """Answer every merge queue GraphQL read with ``answer``, raising it when it is an exception."""

    def graphql(query: str, variables: dict[str, str], run: Callable[..., Any] = print) -> Any:
        seen.append((query, variables, run))
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(merge_queue, "graphql", graphql)


@pytest.mark.feature("merge-pass-queue-group-limit")
def test_without_a_limit_every_green_released_pull_request_queues_in_ledger_order(merging: SimpleNamespace) -> None:
    released(merging, NOW - 1_000, rank="urgent")
    assert merging.run() == [f"queued {URL} for task t1", f"queued {OTHER} for task t3"]
    assert merging.queued == [("queue", URL), ("queue", OTHER)]


@pytest.mark.feature("merge-pass-queue-group-limit")
def test_the_merge_group_limit_defaults_to_two_and_loads_for_swarms_stored_before_the_setting() -> None:
    import fakeredis

    assert SwarmConfig("sw", "/repo", 0, 0).merge_groups == 2
    store = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    store.create(SwarmConfig("sw", "/repo", max_eng=2, max_ci=1))
    store.redis.hdel(store.key("sw", "config"), "merge_groups")
    assert store.config("sw").merge_groups == 2


@pytest.mark.feature("merge-pass-queue-group-limit")
def test_swarm_set_stores_the_merge_group_limit_and_zero_turns_it_off(env: tuple[Any, ...]) -> None:
    saved = env[0]
    run("sw", "create", "--repo", "/repo")
    assert run("sw", "set", "merge-groups=3") == 0
    assert saved.config("sw").merge_groups == 3
    assert run("sw", "set", "merge-groups=0") == 0
    assert saved.config("sw").merge_groups == 0


@pytest.mark.feature("merge-pass-queue-group-limit")
def test_the_queue_read_counts_the_entries_that_build_or_wait_to_build(monkeypatch: pytest.MonkeyPatch) -> None:
    def runner(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("the answered read runs no command")

    seen: list[tuple[str, dict[str, str], Callable[..., Any]]] = []
    nodes = [{"state": state} for state in STATES]
    answering(monkeypatch, {"resource": {"repository": {"mergeQueue": {"entries": {"nodes": nodes}}}}}, seen)
    assert merge_queue.building(URL, runner) == 3
    assert seen == [(merge_queue.ENTRIES, {"url": URL}, runner)]
    assert 'mergeQueue(branch: "dev")' in merge_queue.ENTRIES and "entries(first: 100)" in merge_queue.ENTRIES


@pytest.mark.feature("merge-pass-queue-group-limit")
def test_a_repository_without_a_merge_queue_builds_no_group(monkeypatch: pytest.MonkeyPatch) -> None:
    answering(monkeypatch, {"resource": {"repository": {"mergeQueue": None}}}, [])
    assert merge_queue.building(URL) == 0


@pytest.mark.feature("merge-pass-queue-group-limit")
@pytest.mark.parametrize(
    "answer",
    [
        SwarmError("GitHub API: timed out"),
        {"resource": None},
        {},
        {"resource": {"repository": {"mergeQueue": {"entries": {"nodes": [{}]}}}}},
    ],
)
def test_an_unanswered_queue_read_counts_nothing(monkeypatch: pytest.MonkeyPatch, answer: Any) -> None:
    answering(monkeypatch, answer, [])
    assert merge_queue.building(URL) is None


@pytest.mark.feature("merge-pass-queue-group-limit")
def test_a_full_merge_queue_holds_a_green_released_pull_request_and_tells_its_task_once(
    merging: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    reads: list[str] = []
    merging.pulls[URL] = GREEN
    for minutes in (0, 1, 25):
        assert passing(merging, room(2, reads), NOW + minutes * 60_000) == []
    assert merging.queued == [] and reads == [URL] * 3
    assert _holds(capsys) == [HOLD + FULL.format(building=2)] * 3
    assert merging.ledger.comments == [("t1", ready.ROOMLESS.format(url=URL, building=2), "notice")]
    assert (merging.rows["t1"]["state"], merging.rows["t1"]["awaiting"]) == ("pr", "merge")


@pytest.mark.feature("enqueue-paths-respect-merge-groups")
def test_a_shared_enqueue_hold_does_not_consume_room_or_claim_success(merging: SimpleNamespace) -> None:
    merging.pulls[URL] = GREEN
    merging.queue = lambda *args, **kwargs: {"waiting": "queue filled after the pass read"}
    available = ready.Room(2, read=lambda url: 0)
    assert passing(merging, available) == []
    assert available.entries == {URL.rpartition("/pull/")[0]: 0}
    assert (merging.rows["t1"]["state"], merging.rows["t1"]["awaiting"]) == ("pr", "merge")


@pytest.mark.feature("enqueue-paths-respect-merge-groups")
def test_a_held_worker_cli_request_is_queued_by_the_merge_pass(
    merging: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    import argparse

    from scripts.review import gate as review
    from scripts.swarm import cli

    row = merging.rows["t1"]
    row.pop("awaiting", None)
    ready.forget(merging.store, "sw", "t1")
    agent = SimpleNamespace(name=row["claimed_by"], task="t1", lane="eng")
    monkeypatch.setattr(merging.store, "config", lambda slug: SimpleNamespace(merge_groups=2))
    monkeypatch.setattr(cli, "_hotfix_master", lambda *args: False)
    monkeypatch.setattr(cli, "_me", lambda *args: agent)
    monkeypatch.setattr(cli, "_worker", lambda *args: agent)
    monkeypatch.setattr(cli, "_require_target", lambda *args: None)
    monkeypatch.setattr(cli.done_gate, "require_local", lambda *args: None)
    monkeypatch.setattr(review, "queue_admit", lambda *args: None)
    monkeypatch.setattr(cli, "now_ms", lambda: NOW)
    monkeypatch.setattr(cli, "LedgerClient", lambda: merging.ledger)

    def update_task(slug: str, task_id: str, fields: dict[str, Any], by: str) -> None:
        assert slug == "sw" and task_id == "t1" and by == agent.name
        row.update(fields)

    monkeypatch.setattr(merging.ledger, "update_task", update_task)
    monkeypatch.setattr(ready, "_checkout", lambda *args: TOP)
    monkeypatch.setattr(merge_queue, "operate", lambda *args, **kwargs: {"waiting": "full", "head": HEAD})
    cli.cmd_merge(merging.store, argparse.Namespace(action="queue", slug="sw", url=URL))
    found = ready.record(merging.store, "sw", "t1")
    assert found is not None and found["on"]["kind"] == "checks"
    assert row["awaiting"] == "merge"
    merging.pulls[URL] = GREEN
    assert passing(merging, ready.Room(2, read=lambda url: 2)) == []
    assert passing(merging, ready.Room(2, read=lambda url: 1)) == [f"queued {URL} for task t1"]
    assert merging.queued == [("queue", URL)]


@pytest.mark.feature("merge-pass-queue-group-limit")
def test_a_pull_request_queued_after_a_full_queue_hold_is_told_again_at_its_next_hold(
    merging: SimpleNamespace,
) -> None:
    merging.pulls[URL] = GREEN
    assert passing(merging, room(3)) == []
    assert passing(merging, room(1), NOW + 60_000) == [f"queued {URL} for task t1"]
    found = ready.record(merging.store, "sw", "t1")
    assert found is not None and "room" not in found


@pytest.mark.feature("merge-pass-queue-group-limit")
def test_a_full_queue_hold_after_a_failed_queue_call_tells_the_task_again(merging: SimpleNamespace) -> None:
    def timing_out(action: str, url: str, **calls: Any) -> dict[str, Any]:
        raise SwarmError("GitHub API: timed out")

    merging.pulls[URL] = GREEN
    queue = merging.queue
    assert passing(merging, room(2)) == []
    merging.queue = timing_out
    assert passing(merging, room(1), NOW + 60_000) == [f"could not queue {URL} for task t1: GitHub API: timed out"]
    merging.queue = queue
    assert passing(merging, room(2), NOW + 120_000) == []
    assert merging.ledger.comments == [("t1", ready.ROOMLESS.format(url=URL, building=2), "notice")] * 2


@pytest.mark.feature("merge-pass-queue-group-limit")
def test_an_unread_merge_queue_holds_and_keeps_the_green_stall_running(
    merging: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    merging.pulls[URL] = GREEN
    assert passing(merging, room(None)) == []
    assert _holds(capsys) == [HOLD + "GitHub did not answer a read of the merge queue"]
    assert merging.queued == [] and merging.ledger.comments == []
    assert passing(merging, room(None), NOW + 20 * 60_000) == [STALLED]


@pytest.mark.feature("merge-pass-queue-group-limit")
def test_with_room_for_one_group_a_pass_queues_one_of_two_green_released_pull_requests(
    merging: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    reads: list[str] = []
    released(merging, NOW)
    assert passing(merging, room(1, reads), ledger=Covered(merging.rows)) == [f"queued {URL} for task t1"]
    assert merging.queued == [("queue", URL)] and reads == [URL]
    assert _holds(capsys) == [f"sw: merge pass holds task t3 {OTHER}: " + FULL.format(building=2)]


@pytest.mark.feature("merge-pass-queue-group-limit")
def test_under_a_limit_the_longest_released_pull_request_queues_first(merging: SimpleNamespace) -> None:
    released(merging, NOW - 1_000)
    assert passing(merging, room(1), ledger=Covered(merging.rows)) == [f"queued {OTHER} for task t3"]


@pytest.mark.feature("merge-pass-queue-group-limit")
def test_an_urgent_task_queues_ahead_of_a_longer_released_one(merging: SimpleNamespace) -> None:
    released(merging, NOW - 1_000)
    merging.rows["t1"]["rank"] = "urgent"
    assert passing(merging, room(1), ledger=Covered(merging.rows)) == [f"queued {URL} for task t1"]


@pytest.mark.feature("merge-pass-queue-group-limit")
def test_a_focused_task_queues_ahead_of_a_longer_released_one(
    merging: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    judged: list[tuple[str, list[str]]] = []

    def entitled(ledger: Any, slug: str, tasks: list[dict[str, Any]]) -> bool:
        judged.append((slug, [task["id"] for task in tasks]))
        return tasks[0]["id"] == "t1"

    monkeypatch.setattr(queue_priority, "entitled", entitled)
    released(merging, NOW - 1_000)
    assert passing(merging, room(1)) == [f"queued {URL} for task t1"]
    assert judged == [("sw", ["t1"]), ("sw", ["t3"])]


@pytest.mark.feature("merge-pass-queue-group-limit")
@pytest.mark.parametrize("error", [OSError("ledger offline"), LedgerUnreachable("ledger server not answering")])
def test_a_task_whose_focus_read_is_refused_waits_its_released_turn(merging: SimpleNamespace, error: Exception) -> None:
    released(merging, NOW - 1_000)
    ledger = Covered(merging.rows, ("t1",), error)
    assert passing(merging, room(1), ledger=ledger) == [f"queued {OTHER} for task t3"]


@pytest.mark.feature("merge-pass-queue-group-limit")
def test_under_a_limit_released_rows_trade_places_only_among_themselves(merging: SimpleNamespace) -> None:
    released(merging, NOW - 1_000)
    merging.rows["t5"] = {"id": "t5", "state": "pr", "claimed_by": "", "pr_url": OTHER, "awaiting": "merge"}
    limit = ready.Room(3, lambda url: 0)
    assert passing(merging, limit, ledger=Covered(merging.rows)) == [
        f"queued {OTHER} for task t3",
        f"queued {URL} for task t1",
        "task t5 left the merge pass",
    ]
    assert list(merging.rows) == ["t1", "t2", "t3", "t5"]


@pytest.mark.feature("merge-pass-queue-group-limit")
def test_a_recovery_requeue_waits_for_room_in_the_merge_queue(merging: SimpleNamespace) -> None:
    dequeued_transient(merging)
    merging.pulls[URL] = GREEN
    due = NOW + 60_000 + ready.BACKOFF_MS
    assert passing(merging, room(2), due) == []
    assert merging.queued == [("queue", URL), ("dequeue", URL)]
    limit = room(1)
    assert passing(merging, limit, due + 60_000) == [f"queued {URL} for task t1"]
    assert merging.queued[-1] == ("queue", URL) and limit.entries == {"https://github.com/o/r": 2}


@pytest.mark.feature("merge-pass-queue-group-limit")
def test_a_full_queue_holds_a_recovery_requeue_that_has_no_green_stall_running(merging: SimpleNamespace) -> None:
    dequeued_transient(merging)
    found = ready.record(merging.store, "sw", "t1")
    assert found is not None
    found.pop("green_since", None)
    ready.save(merging.store, "sw", "t1", found)
    merging.pulls[URL] = GREEN
    assert passing(merging, room(2), NOW + 60_000 + ready.BACKOFF_MS) == []
    held = ready.record(merging.store, "sw", "t1")
    assert held is not None and held["room"] is True and "green_since" not in held


@pytest.mark.feature("merge-pass-queue-group-limit")
def test_a_requeue_after_a_green_drop_waits_for_room_in_the_merge_queue(
    merging: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    left_queue_green(merging)
    merging.exits.failures = []
    _holds(capsys)
    assert passing(merging, room(2), NOW + 120_000) == []
    assert merging.queued == [("queue", URL)]
    assert _holds(capsys) == [HOLD + FULL.format(building=2)]
    assert merging.ledger.comments == [("t1", ready.ROOMLESS.format(url=URL, building=2), "notice")]
    found = ready.record(merging.store, "sw", "t1")
    assert found is not None and "requeues" not in found


@pytest.mark.feature("merge-pass-queue-group-limit")
def test_each_repository_merge_queue_has_its_own_room(merging: SimpleNamespace) -> None:
    elsewhere = "https://github.com/o/s/pull/8"
    reads: list[str] = []
    released(merging, NOW, elsewhere)
    limit = ready.Room(2, lambda url: reads.append(url) or (2 if url == URL else 1))
    assert passing(merging, limit, ledger=Covered(merging.rows)) == [f"queued {elsewhere} for task t3"]
    assert reads == [URL, elsewhere] and merging.queued == [("queue", elsewhere)]
    assert limit.entries == {"https://github.com/o/r": 2, "https://github.com/o/s": 2}


@pytest.mark.feature("merge-pass-queue-group-limit")
def test_a_repository_named_pull_keeps_its_own_room() -> None:
    url = "https://github.com/o/pull/pull/8"
    reads: list[str] = []
    limit = ready.Room(2, lambda read: reads.append(read) or 1)
    assert limit.building(url) == 1
    limit.took(url)
    assert limit.building(url) == 2
    assert reads == [url] and limit.entries == {"https://github.com/o/pull": 2}
