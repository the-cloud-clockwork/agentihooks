from typing import Any

import pytest

from scripts.events.config import BusConfig
from scripts.swarm import claim_order, dispatcher, preempt, readiness
from scripts.swarm.store import AgentRecord, RedisStore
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
        return [t["id"] for t in sorted(rows.values(), key=claim_order.key(rows, "", doc))]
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
def test_queued_followup_stays_when_no_planned_offer_arrives() -> None:
    view = snapshot(document(task("follow", "urgent", follow_up=True)))
    window = BusConfig().dedupe_window_ms
    kept = readiness.offer(view.rows["follow"], view, 5_000)
    assert readiness.behind([kept], [], view, 5_000 + window) == set()


@pytest.mark.feature("swarm-followup-back-of-queue")
def test_focused_followup_with_a_missing_dependency_waits_without_crashing() -> None:
    doc = document(
        task("follow", "urgent", follow_up=True, depends_on=["ghost"]),
        freezes=[{"verb": "focus", "target": "tasks/follow", "by": "operator"}],
    )
    view = snapshot(doc)
    assert view.admitted == frozenset({"follow", "ghost"})
    assert readiness.offers(view, 5_000) == []


@pytest.mark.feature("swarm-followup-back-of-queue")
def test_dependency_guard_does_not_promote_a_followup() -> None:
    doc = document(
        task("follow", "urgent", follow_up=True, depends_on=["done"]),
        task("normal"),
        task("low", "low"),
        task("done", state="done"),
    )
    assert dispatcher.guarded(doc, "") == set()
    assert dispatcher.queue(doc, "") == ["normal", "low", "follow"]


@pytest.mark.feature("swarm-followup-back-of-queue")
def test_back_of_queue_followup_does_not_preempt() -> None:
    follow = task("follow", "urgent", follow_up=True)
    doc = document(follow)
    assert not preempt.preferred(follow, doc, hierarchy.project(doc)[0])


@pytest.mark.feature("swarm-followup-back-of-queue")
@pytest.mark.parametrize("path", ["claim", "dispatcher", "readiness"])
@pytest.mark.parametrize("author", ["operator", "dispatcher", "swarm"])
def test_only_operator_rank_pins_exempt_followups(path: str, author: str) -> None:
    doc = document(
        task("follow", "urgent", follow_up=True),
        task("normal"),
        task("low", "low"),
        _meta={"stamps": {"tasks/follow/rank": {"by": author}}},
    )
    assert ordered(doc, path) == (["follow", "normal", "low"] if author == "operator" else ["normal", "low", "follow"])


@pytest.mark.feature("swarm-followup-back-of-queue")
@pytest.mark.parametrize("path", ["claim", "dispatcher", "readiness"])
@pytest.mark.parametrize("exception", ["ordered", "focused"])
def test_followups_inherit_operator_priority_from_their_phase(path: str, exception: str) -> None:
    doc = document(task("follow", "urgent", follow_up=True), task("low", "low"))
    if exception == "ordered":
        doc["phases"][0]["ordered"] = {"at": 100, "by": "operator", "quote": "Do this phase first"}
    else:
        doc["freezes"] = [{"verb": "focus", "target": "phases/p", "by": "operator"}]
    assert ordered(doc, path)[0] == "follow"


@pytest.mark.feature("swarm-followup-back-of-queue")
@pytest.mark.parametrize("exception", ["ordered", "pinned", "focused", "planned"])
def test_prioritized_tasks_keep_preemption(exception: str) -> None:
    follow = task("follow", "urgent", follow_up=exception != "planned")
    doc = document(follow)
    if exception == "ordered":
        follow["ordered"] = {"at": 100}
    elif exception == "pinned":
        doc["_meta"] = {"stamps": {"tasks/follow/rank": {"by": "operator"}}}
    elif exception == "focused":
        follow["rank"] = "normal"
        doc["freezes"] = [{"verb": "focus", "target": "tasks/follow", "by": "operator"}]
    assert preempt.preferred(follow, doc, hierarchy.project(doc)[0])


@pytest.mark.feature("swarm-followup-back-of-queue")
@pytest.mark.parametrize("path", ["claim", "dispatcher", "readiness"])
def test_normal_ordered_followup_leads_even_when_listed_last(path: str) -> None:
    doc = document(task("planned"), task("follow", follow_up=True, ordered={"at": 100}))
    assert ordered(doc, path) == ["follow", "planned"]


@pytest.mark.feature("swarm-followup-back-of-queue")
@pytest.mark.parametrize("path", ["claim", "dispatcher", "readiness"])
def test_ordered_followups_keep_oldest_order_first(path: str) -> None:
    doc = document(
        task("newer", follow_up=True, ordered={"at": 200}),
        task("planned"),
        task("older", follow_up=True, ordered={"at": 100}),
    )
    assert ordered(doc, path) == ["older", "newer", "planned"]


@pytest.mark.feature("swarm-followup-back-of-queue")
@pytest.mark.parametrize("path", ["claim", "dispatcher", "readiness"])
def test_an_older_ordered_planned_task_precedes_a_later_ordered_followup(path: str) -> None:
    doc = document(
        task("follow", follow_up=True, ordered={"at": 200}),
        task("rest"),
        task("planned", ordered={"at": 100}),
    )
    assert ordered(doc, path) == ["planned", "follow", "rest"]


@pytest.mark.feature("swarm-followup-back-of-queue")
@pytest.mark.parametrize("path", ["claim", "dispatcher", "readiness"])
def test_an_earlier_ordered_followup_precedes_a_later_ordered_planned_task(path: str) -> None:
    doc = document(task("planned", ordered={"at": 200}), task("follow", follow_up=True, ordered={"at": 100}))
    assert ordered(doc, path) == ["follow", "planned"]


@pytest.mark.feature("swarm-followup-back-of-queue")
@pytest.mark.parametrize("path", ["claim", "dispatcher", "readiness"])
@pytest.mark.parametrize("preferred", ["urgent", "focused"])
def test_preferred_planned_work_precedes_an_ordered_followup(path: str, preferred: str) -> None:
    doc = document(
        task("follow", follow_up=True, ordered={"at": 100}),
        task("rest"),
        task("planned", "urgent" if preferred == "urgent" else "normal"),
    )
    if preferred == "focused":
        doc["freezes"] = [{"verb": "focus", "target": "tasks/planned", "by": "operator"}]
    expected = ["planned"] if preferred == "focused" and path == "readiness" else ["planned", "follow", "rest"]
    assert ordered(doc, path) == expected


@pytest.mark.feature("swarm-followup-back-of-queue")
def test_the_dispatcher_breaks_chain_ties_by_operator_order_after_chain_depth() -> None:
    doc = document(
        task("tail", depends_on=["head"]),
        task("follow", follow_up=True, ordered={"at": 100}),
        task("head"),
        task("rest"),
    )
    assert dispatcher.queue(doc, "") == ["head", "follow", "tail", "rest"]


@pytest.mark.feature("swarm-followup-back-of-queue")
@pytest.mark.parametrize("path", ["claim", "dispatcher", "readiness"])
@pytest.mark.parametrize("quoted", [False, True])
def test_only_operator_backed_focus_exempts_followups(path: str, quoted: bool) -> None:
    focus = {"verb": "focus", "target": "tasks/follow", "by": "master"}
    if quoted:
        focus["quote"] = "Do this follow up first"
    doc = document(task("follow", "urgent", follow_up=True), task("planned"), freezes=[focus])
    expected = ["follow"] if path == "readiness" else ["follow", "planned"]
    assert ordered(doc, path) == (expected if quoted else ["planned", "follow"])
    assert preempt.preferred(doc["tasks"][0], doc, hierarchy.project(doc)[0]) is quoted


@pytest.mark.feature("swarm-followup-back-of-queue")
def test_preemption_classifies_followups_once_per_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    doc = document(
        task("first", "urgent"),
        task("second", "urgent"),
        task("follow", "urgent", follow_up=True),
        task("holder1", state="claimed"),
        task("holder2", state="claimed"),
    )
    rows = {t["id"]: t for t in doc["tasks"]}
    holders = [AgentRecord("engineer@1-1", "eng", "holder1"), AgentRecord("engineer@1-2", "eng", "holder2")]
    full = {"eng": (doc["tasks"][:3], holders)}
    placement = preempt.Placement(safe=lambda holder: True)
    preempt.step("sw", store, rows, doc, full, 1, placement)
    calls: list[dict[str, Any]] = []
    classify = claim_order.deferred

    def counted(found: dict[str, Any]) -> set[str]:
        calls.append(found)
        return classify(found)

    monkeypatch.setattr(claim_order, "deferred", counted)
    actions = preempt.step("sw", store, rows, doc, full, 2, placement)
    assert len(actions) == 2
    assert calls == [doc]


@pytest.mark.feature("swarm-followup-back-of-queue")
def test_preemption_asks_a_deferred_followup_holder_before_planned_work() -> None:
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    doc = document(
        task("first", "urgent"),
        task("planned", "low", state="claimed"),
        task("follow", "urgent", follow_up=True, state="claimed"),
    )
    rows = {t["id"]: t for t in doc["tasks"]}
    holders = [AgentRecord("engineer@1-1", "eng", "planned"), AgentRecord("engineer@1-2", "eng", "follow")]
    full = {"eng": (doc["tasks"][:1], holders)}
    placement = preempt.Placement(safe=lambda holder: True)
    preempt.step("sw", store, rows, doc, full, 1, placement)
    preempt.step("sw", store, rows, doc, full, 2, placement)
    assert preempt.take_victim(store, "sw", "engineer@1-2")
    assert not preempt.take_victim(store, "sw", "engineer@1-1")
