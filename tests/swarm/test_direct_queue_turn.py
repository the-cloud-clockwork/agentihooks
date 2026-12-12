"""A worker's own merge queue command under a merge group limit waits behind a released task the merge pass holds for
room whose turn comes first, records a ready hold, and leaves the free slot to the merge pass's turn order."""

import argparse
import json
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.review import gate as review
from scripts.swarm import cli, merge_queue, ready
from tests.swarm.test_merge_room import OTHER, Covered, passing, released, room
from tests.swarm.test_ready import AGENT, HEAD, NOW, TOP, URL, merging

_fixtures = merging


class Tasks(Covered):
    """The covered ready ledger that lists its rows as the tasks collection and takes any writer's task update."""

    def __init__(self, rows: dict[str, dict[str, Any]], listed: bool = True) -> None:
        super().__init__(rows)
        self.listed = listed

    def tasks(self, slug: str) -> list[dict[str, Any]]:
        assert slug == "sw" and self.listed
        return list(self.rows.values())

    def update_task(
        self,
        slug: str,
        task_id: str,
        fields: dict[str, Any],
        by: str = "swarm",
        if_state: Any = (),
        if_match: Any = None,
    ) -> dict[str, Any]:
        assert slug == "sw"
        self.rows[task_id].update(fields)
        return dict(self.rows[task_id])


def direct(
    merging: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    groups: int = 2,
    queued: bool = False,
    state: str | None = "OPEN",
) -> tuple[Tasks, list[str]]:
    """Make task t1 a claimed, unreleased worker task and route its merge queue command through fakes; return the
    ledger and the merge queue actions the command asked for."""
    row = merging.rows["t1"]
    row.pop("awaiting", None)
    row["state"] = "claimed"
    ready.forget(merging.store, "sw", "t1")
    ledger = Tasks(merging.rows, listed=bool(groups))
    agent = SimpleNamespace(name=AGENT, task="t1", lane="eng")
    actions: list[str] = []

    def operate(action: str, url: str, **calls: Any) -> dict[str, Any]:
        actions.append(action)
        return {"url": url, "state": "OPEN", "head": HEAD, "queued": queued or action == "queue", "entry": None}

    monkeypatch.setattr(
        merging.store, "config", lambda slug: SimpleNamespace(merge_groups=groups if slug == "sw" else 0)
    )
    monkeypatch.setattr(cli, "_hotfix_master", lambda *args: False)
    monkeypatch.setattr(cli, "_me", lambda *args: agent)
    monkeypatch.setattr(cli, "_worker", lambda *args: agent)
    monkeypatch.setattr(cli, "_require_target", lambda *args: None)
    monkeypatch.setattr(cli.done_gate, "require_local", lambda *args: None)
    monkeypatch.setattr(review, "queue_admit", lambda *args: None)
    monkeypatch.setattr(cli, "now_ms", lambda: NOW)
    monkeypatch.setattr(cli, "LedgerClient", lambda: ledger)
    monkeypatch.setattr(ready, "_checkout", lambda *args: TOP)
    monkeypatch.setattr(merge_queue, "operate", operate)
    pull = None if state is None else SimpleNamespace(head=HEAD, queued=queued, state=state)
    monkeypatch.setattr(cli.ledger_events, "view", lambda url: pull if url == URL else None)
    return ledger, actions


def held(merging: SimpleNamespace, **fields: Any) -> None:
    """Release task t3 one second before now and mark its ready record held for room by the merge pass."""
    released(merging, NOW - 1_000, **fields)
    found = ready.record(merging.store, "sw", "t3")
    assert found is not None
    ready.save(merging.store, "sw", "t3", {**found, "room": True})


def queue(merging: SimpleNamespace, capsys: pytest.CaptureFixture[str]) -> dict[str, Any]:
    cli.cmd_merge(merging.store, argparse.Namespace(action="queue", slug="sw", url=URL))
    return json.loads(capsys.readouterr().out)


@pytest.mark.feature("direct-queue-waits-held-turn")
def test_a_direct_queue_waits_behind_a_held_urgent_task_that_then_takes_the_free_slot(
    merging: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ledger, actions = direct(merging, monkeypatch)
    held(merging, rank="urgent")
    result = queue(merging, capsys)
    assert "queue" not in actions
    assert result["waiting"] == ready.BEHIND.format(task="t3") and result["ahead"] == "t3" and result["url"] == URL
    assert result["head"] == HEAD and result["queued"] is False
    found = ready.record(merging.store, "sw", "t1")
    assert found is not None and found["on"]["kind"] == "checks" and found["at"] == NOW
    assert merging.rows["t1"]["awaiting"] == "merge"
    assert passing(merging, room(1), ledger=ledger) == [f"queued {OTHER} for task t3"]
    assert merging.queued == [("queue", OTHER)]


@pytest.mark.feature("direct-queue-waits-held-turn")
def test_a_direct_queue_waits_behind_a_held_task_released_earlier(
    merging: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _, actions = direct(merging, monkeypatch)
    held(merging)
    assert queue(merging, capsys)["ahead"] == "t3"
    assert "queue" not in actions


@pytest.mark.feature("direct-queue-waits-held-turn")
def test_an_urgent_worker_whose_turn_comes_first_queues_directly(
    merging: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _, actions = direct(merging, monkeypatch)
    merging.rows["t1"]["rank"] = "urgent"
    held(merging)
    result = queue(merging, capsys)
    assert actions[-1] == "queue" and result["queued"] and "waiting" not in result
    assert ready.record(merging.store, "sw", "t1") is None


@pytest.mark.feature("direct-queue-waits-held-turn")
def test_a_released_task_not_held_for_room_never_holds_a_direct_queue(
    merging: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _, actions = direct(merging, monkeypatch)
    released(merging, NOW - 1_000, rank="urgent")
    result = queue(merging, capsys)
    assert actions[-1] == "queue" and "waiting" not in result


@pytest.mark.feature("direct-queue-waits-held-turn")
def test_without_a_merge_group_limit_a_direct_queue_reads_no_tasks(
    merging: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _, actions = direct(merging, monkeypatch, groups=0)
    held(merging, rank="urgent")
    result = queue(merging, capsys)
    assert actions == ["queue"] and "waiting" not in result


@pytest.mark.feature("direct-queue-waits-held-turn")
def test_a_pull_request_already_in_the_merge_queue_is_not_held_back(
    merging: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _, actions = direct(merging, monkeypatch, queued=True)
    held(merging, rank="urgent")
    result = queue(merging, capsys)
    assert actions[-1] == "queue" and "waiting" not in result
    assert ready.record(merging.store, "sw", "t1") is None


def first(merging: SimpleNamespace, task_id: str) -> None:
    """Move task ``task_id`` to the front of the ledger order."""
    rows = merging.rows
    moved = {task_id: rows.pop(task_id), **rows}
    rows.clear()
    rows.update(moved)


def tied(merging: SimpleNamespace) -> None:
    """Give held task t3 the same ready time as the unreleased worker's turn."""
    found = ready.record(merging.store, "sw", "t3")
    assert found is not None
    ready.save(merging.store, "sw", "t3", {**found, "at": NOW})


@pytest.mark.feature("direct-queue-waits-held-turn")
def test_a_worker_before_a_held_task_with_an_equal_turn_in_ledger_order_queues_directly(
    merging: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _, actions = direct(merging, monkeypatch)
    held(merging)
    tied(merging)
    result = queue(merging, capsys)
    assert actions[-1] == "queue" and "waiting" not in result


@pytest.mark.feature("direct-queue-waits-held-turn")
def test_a_held_task_with_an_equal_turn_before_the_worker_in_ledger_order_goes_first(
    merging: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _, actions = direct(merging, monkeypatch)
    held(merging)
    tied(merging)
    first(merging, "t3")
    assert queue(merging, capsys)["ahead"] == "t3"
    assert "queue" not in actions


@pytest.mark.feature("direct-queue-waits-held-turn")
def test_a_room_record_of_a_task_no_longer_released_never_holds_a_direct_queue(
    merging: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _, actions = direct(merging, monkeypatch)
    held(merging, rank="urgent")
    merging.rows["t3"]["awaiting"] = ""
    result = queue(merging, capsys)
    assert actions[-1] == "queue" and "waiting" not in result


@pytest.mark.feature("direct-queue-waits-held-turn")
@pytest.mark.parametrize("state", [None, "MERGED", "CLOSED"])
def test_an_unread_or_closed_pull_request_keeps_the_direct_path(
    merging: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], state: str | None
) -> None:
    _, actions = direct(merging, monkeypatch, state=state)
    held(merging, rank="urgent")
    result = queue(merging, capsys)
    assert actions[-1] == "queue" and "waiting" not in result
    assert ready.record(merging.store, "sw", "t1") is None


@pytest.mark.feature("direct-queue-waits-held-turn")
def test_a_worker_whose_task_the_ledger_does_not_list_queues_directly(
    merging: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _, actions = direct(merging, monkeypatch)
    held(merging, rank="urgent")
    del merging.rows["t1"]
    result = queue(merging, capsys)
    assert actions[-1] == "queue" and "waiting" not in result


@pytest.mark.feature("direct-queue-waits-held-turn")
def test_a_caller_without_a_task_never_waits_its_turn(
    merging: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _, actions = direct(merging, monkeypatch)
    held(merging, rank="urgent")
    monkeypatch.setattr(cli, "_hotfix_master", lambda *args: True)
    result = queue(merging, capsys)
    assert actions == ["queue"] and "waiting" not in result
