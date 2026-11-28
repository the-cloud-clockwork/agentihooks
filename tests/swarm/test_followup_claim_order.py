from typing import Any

import pytest

from scripts.events.config import BusConfig
from scripts.swarm import claim_order, dispatcher, preempt, readiness
from scripts.swarm_ledger.repository import hierarchy


def task(task_id: str, rank: str = "normal", **extra: Any) -> dict[str, Any]:
    return {
        "id": task_id,
        "title": task_id,
        "phase": "p",
        "state": "open",
        "lane": "eng",
        "rank": rank,
        "depends_on": [],
        **extra,
    }


def document(*tasks: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {"overview": "o", "phases": [{"id": "p", "depends_on": []}], "tasks": list(tasks), **extra}


def snapshot(doc: dict[str, Any]) -> readiness.Snapshot:
    rows = {t["id"]: t for t in doc["tasks"]}
    return readiness.Snapshot("sw", rows, doc, hierarchy.project(doc)[0], "", lambda _: False, lambda _: True)


def ordered(doc: dict[str, Any], path: str) -> list[str]:
    if path == "claim":
        rows = {t["id"]: t for t in doc["tasks"]}
        return [t["id"] for t in sorted(rows.values(), key=claim_order.key(rows, ""))]
    if path == "dispatcher":
        return dispatcher.queue(doc, "")
    return [event.key for event in readiness.offers(snapshot(doc), 5_000)]


@pytest.mark.feature("swarm-followup-back-of-queue")
@pytest.mark.parametrize("path", ["claim", "dispatcher", "readiness"])
def test_planned_work_keeps_its_existing_order(path: str) -> None:
    doc = document(task("urgent", "urgent"), task("normal"), task("low", "low"))
    assert ordered(doc, path) == ["urgent", "normal", "low"]


@pytest.mark.feature("swarm-followup-back-of-queue")
@pytest.mark.parametrize("path", ["claim", "dispatcher", "readiness"])
@pytest.mark.parametrize("rank", ["urgent", "high", "normal", "low"])
def test_followups_claim_after_all_planned_work(path: str, rank: str) -> None:
    doc = document(task("follow", rank, follow_up=True), task("normal"), task("low", "low"))
    assert ordered(doc, path) == ["normal", "low", "follow"]


@pytest.mark.feature("swarm-followup-back-of-queue")
@pytest.mark.parametrize("path", ["claim", "dispatcher", "readiness"])
@pytest.mark.parametrize("exception", ["ordered", "pinned", "focused"])
def test_operator_prioritized_followups_keep_their_priority(path: str, exception: str) -> None:
    follow = task("follow", "urgent", follow_up=True)
    doc = document(follow, task("normal"), task("low", "low"))
    if exception == "ordered":
        follow["ordered"] = {"at": 100, "by": "operator", "quote": "Do this first"}
    elif exception == "pinned":
        doc["_meta"] = {"stamps": {"tasks/follow/rank": {"by": "operator"}}}
    else:
        doc["freezes"] = [{"verb": "focus", "target": "tasks/follow", "by": "operator"}]
    assert ordered(doc, path)[0] == "follow"


@pytest.mark.feature("swarm-followup-back-of-queue")
def test_queued_followup_moves_behind_new_planned_work() -> None:
    view = snapshot(document(task("follow", "urgent", follow_up=True), task("low", "low")))
    window = BusConfig().dedupe_window_ms
    kept = readiness.offer(view.rows["follow"], view, 5_000)
    fresh = readiness.offer(view.rows["low"], view, 5_000 + window)
    assert readiness.behind([kept], [fresh], view, 5_000 + window) == {kept.id}


@pytest.mark.feature("swarm-followup-back-of-queue")
def test_back_of_queue_followup_does_not_preempt() -> None:
    follow = task("follow", "urgent", follow_up=True)
    doc = document(follow)
    assert not preempt.preferred(follow, doc, hierarchy.project(doc)[0])
