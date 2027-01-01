"""The order waiting tick step notes each open operator order nobody works on, and past thirty minutes the master
gets an order waiting health finding."""

from importlib import import_module
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.tick import registry
from scripts.tick.steps import hook_domains
from tests.swarm.test_freeze import record, task
from tests.swarm.test_order_check import ORDER, held_view, ledger_doc

SLUG = "sw"
MINUTE = 60_000
START = 1_800_000_000_000


@pytest.fixture
def store() -> Any:
    from scripts.swarm.store import RedisStore, SwarmConfig
    from tests.store_double import StoreDouble

    found = RedisStore(StoreDouble())
    found.create(SwarmConfig(SLUG, "/repo", max_eng=2, max_ci=1))
    return found


def watched(store: Any, ledger: dict[str, Any], minutes: int, start: int = START) -> list[Any]:
    """The findings once the step saw the ledger at the start and again the given minutes later."""
    from scripts.swarm.health import order_waiting

    order_waiting.observe(store, SLUG, ledger, start)
    order_waiting.observe(store, SLUG, ledger, start + minutes * MINUTE)
    return order_waiting.findings(store, SLUG)


@pytest.mark.feature("swarm-order-waiting-finding")
@pytest.mark.parametrize("state", ["open", "claimed", "pr"])
def test_observation_only_reports_and_respects_the_thirty_minute_boundary(store: Any, state: str) -> None:
    from copy import deepcopy

    ledger = ledger_doc([task("t1", state=state)], p1=ORDER)
    before = deepcopy(ledger)
    assert watched(store, ledger, 30) == []
    found = watched(store, ledger, 31)
    assert bool(found) == (state == "open")
    assert ledger == before


@pytest.mark.feature("swarm-order-waiting-finding")
def test_order_waiting() -> None:
    """The order waiting step registers in group wrapper phases on the slow lane with its feature and ports."""
    import_module("scripts.tick.steps.orders")
    found = {step.name: step for step in registry.steps()}["order waiting"]
    assert (found.group, found.lane, found.feature, found.effects) == (
        "wrapper phases",
        "slow",
        "swarm-order-waiting-finding",
        frozenset({"coordination"}),
    )
    assert (found.reads, found.interval_s) == (hook_domains("doc"), 600)


@pytest.mark.feature("swarm-order-waiting-finding")
def test_an_order_with_open_tasks_and_nothing_in_flight_past_thirty_minutes_is_a_finding(store: Any) -> None:
    tasks = [task("t1"), task("t2", depends_on=["t9"]), task("t9", phase="p2")]
    ledger = ledger_doc(tasks, p1=ORDER)
    assert watched(store, ledger, 30) == []
    found = watched(store, ledger, 31)
    assert [(one.kind, one.subject, one.measure, one.threshold) for one in found] == [
        ("order waiting", "t1", 31, "thirty minutes"),
        ("order waiting", "t2", 31, "thirty minutes"),
    ]
    assert all("phases/p1 Build" in one.summary for one in found)
    assert found[0].evidence == ("claimable",)
    assert found[1].evidence == ("it waits on task t9",)
    assert all(one.evidence_identity == (START,) for one in found)


@pytest.mark.feature("swarm-order-waiting-finding")
def test_an_order_whose_open_tasks_are_all_claimable_says_nobody_claimed_one(store: Any) -> None:
    found = watched(store, ledger_doc([task("t1"), task("t2")], p1=ORDER), 45)
    assert [one.subject for one in found] == ["t1", "t2"]
    assert all("unclaimed" in one.summary and "45 minutes" in one.summary for one in found)
    assert all(one.evidence == ("claimable",) for one in found)


@pytest.mark.feature("swarm-order-waiting-finding")
@pytest.mark.parametrize("busy", [{"state": "claimed", "claimed_by": "engineer@one"}, {"state": "pr"}])
def test_work_in_flight_under_an_order_drops_it_and_the_wait_starts_again(store: Any, busy: dict[str, str]) -> None:
    from scripts.swarm.health import order_waiting

    rows = [task("t1"), task("t2")]
    ledger = ledger_doc(rows, p1=ORDER)
    assert len(watched(store, ledger, 31)) == 2
    rows[0].update(busy)
    order_waiting.observe(store, SLUG, ledger, START + 32 * MINUTE)
    [sister] = order_waiting.findings(store, SLUG)
    assert (sister.subject, sister.evidence_identity) == ("t2", (START,))
    rows[0].update(state="open", claimed_by="")
    order_waiting.observe(store, SLUG, ledger, START + 40 * MINUTE)
    order_waiting.observe(store, SLUG, ledger, START + 70 * MINUTE)
    assert [one.subject for one in order_waiting.findings(store, SLUG)] == ["t2"]
    order_waiting.observe(store, SLUG, ledger, START + 71 * MINUTE)
    found = order_waiting.findings(store, SLUG)
    assert [(one.subject, one.evidence_identity) for one in found] == [
        ("t1", (START + 40 * MINUTE,)),
        ("t2", (START,)),
    ]


@pytest.mark.feature("swarm-order-waiting-finding")
def test_an_order_with_no_open_task_a_done_order_and_a_ledger_without_orders_raise_none(store: Any) -> None:
    assert watched(store, ledger_doc([task("t5", state="done")], p1=ORDER), 90) == []
    assert watched(store, ledger_doc([task("t2", out_of_scope=True)], p1=ORDER), 90) == []
    assert watched(store, ledger_doc([task("t1", state="done", ordered=ORDER)]), 90) == []
    assert watched(store, ledger_doc([task("t1")]), 90) == []


@pytest.mark.feature("swarm-order-waiting-finding")
def test_each_pass_stores_its_time_and_keeps_the_time_an_order_was_first_seen_waiting(store: Any) -> None:
    from scripts.swarm.health import order_waiting

    ledger = ledger_doc([task("t1"), task("t2", depends_on=["t9"]), task("t9", phase="p2")], p1=ORDER)
    assert order_waiting.read(store, SLUG) == {}
    assert order_waiting.findings(store, SLUG) == []
    order_waiting.observe(store, SLUG, ledger, START)
    order_waiting.observe(store, SLUG, ledger, START + MINUTE)
    noted = order_waiting.read(store, SLUG)
    assert noted["at"] == START + MINUTE
    assert {name: row["since"] for name, row in noted["tasks"].items()} == {"t1": START, "t2": START}
    assert store.redis.get(store.key(SLUG, "order-waiting")) is not None


@pytest.mark.feature("swarm-order-waiting-finding")
def test_an_ordered_task_and_an_ordered_phase_are_each_one_finding(store: Any) -> None:
    ledger = ledger_doc(
        [task("t1", title="Seats", ordered=ORDER), task("t7", phase="p2", title="Rooms", ordered=ORDER)], p1=ORDER
    )
    found = watched(store, ledger, 40)
    assert [one.subject for one in found] == ["t1", "t7"]
    assert "Seats" in found[0].summary
    assert "Rooms" in found[1].summary


@pytest.mark.feature("swarm-order-waiting-finding")
def test_an_order_with_work_in_flight_or_a_shorter_wait_never_hides_one_that_waited_longer(store: Any) -> None:
    from scripts.swarm.health import order_waiting

    rows = [
        task("t1", state="claimed", claimed_by="engineer@one"),
        task("t7", phase="p2", title="Rooms", ordered={**ORDER, "at": 9}),
    ]
    ledger = ledger_doc(rows, p1=ORDER)
    order_waiting.observe(store, SLUG, ledger, START)
    rows[0].update(state="open", claimed_by="")
    order_waiting.observe(store, SLUG, ledger, START + 20 * MINUTE)
    order_waiting.observe(store, SLUG, ledger, START + 31 * MINUTE)
    assert [found.subject for found in order_waiting.findings(store, SLUG)] == ["t7"]


@pytest.mark.feature("swarm-order-waiting-finding")
def test_a_view_without_slices_counts_every_task_filed_under_a_slice(store: Any) -> None:
    under = {"slice": "slices/a.first"}
    working = ledger_doc([task("t1", **under, state="pr"), task("t2", **under), task("t3")], p1=ORDER)
    assert [one.subject for one in watched(store, held_view(working), 31)] == ["t2", "t3"]


@pytest.mark.feature("swarm-order-waiting-finding")
def test_the_order_is_read_with_the_doctor_fix_phase_of_its_swarm(store: Any) -> None:
    from scripts.doctor import loop, priming
    from scripts.swarm.store import SwarmConfig

    store.create(SwarmConfig("fix", "/repo", max_eng=1, max_ci=1, template=priming.TEMPLATE))
    ledger = ledger_doc(
        [task("t1", phase=loop.FIX_PHASE), task("t9")], record("phases/p1", "focus"), **{loop.FIX_PHASE: ORDER}
    )
    [held] = watched(store, ledger, 31)
    assert held.evidence == ("a focus elsewhere holds it",)
    from scripts.swarm.health import order_waiting

    order_waiting.observe(store, "fix", ledger, START)
    order_waiting.observe(store, "fix", ledger, START + 31 * MINUTE)
    [claimable] = order_waiting.findings(store, "fix")
    assert claimable.evidence == ("claimable",)


@pytest.mark.feature("swarm-order-waiting-finding")
def test_the_step_notes_the_orders_of_the_pass_state(store: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import cli
    from scripts.swarm.health import order_waiting
    from scripts.tick.steps import orders

    state = {"store": store, "slug": SLUG, "doc": ledger_doc([task("t1")], p1=ORDER), "box": {}}
    assert orders._order_waiting(SimpleNamespace(now_ms=lambda: START), state.__getitem__) == []
    assert order_waiting.read(store, SLUG)["at"] == START
    monkeypatch.setattr(cli, "now_ms", lambda: START + 10 * MINUTE)
    registered: Any = {step.name: step for step in registry.steps()}["order waiting"]
    assert registered.call(None, state.__getitem__) == []
    assert state["box"] == {}
    assert order_waiting.read(store, SLUG)["at"] == START + 10 * MINUTE
    assert order_waiting.read(store, SLUG)["tasks"]["t1"]["since"] == START


@pytest.mark.feature("swarm-order-waiting-finding")
def test_the_finding_is_in_the_swarm_status_findings_and_goes_to_the_master_inbox(store: Any) -> None:
    from scripts.swarm import ledger_events, status
    from scripts.swarm.health import order_waiting

    inbox, lead = notice_box(store)
    [found] = watched(store, ledger_doc([task("t1")], p1=ORDER), 31)
    assert found.id == "order-waiting/t1"
    assert order_waiting.findings(store, SLUG) == [found]
    shown = status.findings(store, SLUG, store.config(SLUG), [], [])
    assert [(row["subject"], row["summary"]) for row in shown if row["kind"] == "order waiting"] == [
        (found.subject, found.summary)
    ]
    ledger_events.findings_pass(inbox, store, SLUG, [{"id": found.id, **found.as_dict()}])
    [item] = inbox.pending_items(lead)
    assert found.summary in item.text
    assert "claimable" in item.text


def notice_box(store: Any) -> tuple[Any, str]:
    from scripts.inbox.store import InboxStore
    from scripts.swarm.store import MASTER, AgentRecord

    lead = f"master@{SLUG}"
    store.put_agent(SLUG, AgentRecord("sw-master-1", MASTER, MASTER, pane_id="pm1", seat=lead))
    return InboxStore(store.redis), lead


def shown_tasks(store: Any, *names: str) -> list[dict[str, Any]]:
    return [
        {"id": one.id, **one.as_dict()}
        for one in watched(store, ledger_doc([task(name) for name in names], p1=ORDER), 31)
    ]


@pytest.mark.feature("swarm-order-waiting-finding")
@pytest.mark.parametrize(
    "busy",
    [
        {"state": "claimed", "claimed_by": "engineer@one"},
        {"state": "pr"},
        {"pr_url": "https://github.com/acme/repo/pull/1"},
    ],
)
def test_a_busy_sister_never_hides_the_waiting_task(store: Any, busy: dict[str, str]) -> None:
    found = watched(store, ledger_doc([task("t1", **busy), task("t2")], p1=ORDER), 31)
    assert [one.subject for one in found] == ["t2"]
    assert found[0].evidence == ("claimable",)


@pytest.mark.feature("swarm-order-waiting-finding")
def test_fresh_check_only_tasks_and_inherited_scope_are_not_waiting_work(store: Any) -> None:
    from scripts.swarm import fresh_proof

    rows = [
        task("t1", awaiting=fresh_proof.FRESH),
        task("t2", out_of_scope=True),
        task("t3", phase="p2", ordered=ORDER),
        task("t4"),
    ]
    ledger = ledger_doc(rows, p1=ORDER)
    ledger["phases"][1]["out_of_scope"] = True
    assert [one.subject for one in watched(store, ledger, 31)] == ["t4"]


@pytest.mark.feature("swarm-order-waiting-finding")
def test_the_finding_reuses_the_claim_gate_wait_and_focus_verdicts(store: Any) -> None:
    from scripts.swarm.health import order_check

    ledger = ledger_doc(
        [task("t1", depends_on=["t9"]), task("t2"), task("t9", phase="p2")],
        record("tasks/t1", "wait"),
        record("tasks/t9", "focus"),
        p1=ORDER,
    )
    expected = {one["id"]: one["verdict"] for row in order_check.read(ledger, "", SLUG) for one in row["tasks"]}
    found = watched(store, ledger, 31)
    assert len(found) == 2
    assert {one.subject: one.evidence for one in found} == {name: (answer,) for name, answer in expected.items()}


@pytest.mark.feature("swarm-order-waiting-finding")
def test_old_order_observations_do_not_invent_task_wait_times(store: Any) -> None:
    from scripts.swarm.health import kept, order_waiting

    kept.write(store, SLUG, order_waiting.KEY, START, "orders", {"phases/p1": {"since": START - 60 * MINUTE}})
    ledger = ledger_doc([task("t1")], p1=ORDER)
    order_waiting.observe(store, SLUG, ledger, START + 31 * MINUTE)
    assert order_waiting.findings(store, SLUG) == []
    order_waiting.observe(store, SLUG, ledger, START + 62 * MINUTE)
    assert [one.subject for one in order_waiting.findings(store, SLUG)] == ["t1"]


@pytest.mark.feature("swarm-order-waiting-finding")
def test_a_replacement_at_the_same_count_and_all_new_tasks_are_named_together(store: Any) -> None:
    from scripts.swarm import ledger_events

    inbox, lead = notice_box(store)
    first = shown_tasks(store, "t1")
    ledger_events.findings_pass(inbox, store, SLUG, first)
    replaced = shown_tasks(store, "t2", "t3")
    ledger_events.findings_pass(inbox, store, SLUG, replaced[:1])
    items = inbox.pending_items(lead)
    assert len(items) == 2
    assert replaced[0]["summary"] in items[-1].text
    ledger_events.findings_pass(inbox, store, SLUG, replaced + shown_tasks(store, "t4"))
    items = inbox.pending_items(lead)
    assert len(items) == 3
    assert "t3" in items[-1].text and "t4" in items[-1].text
    assert replaced[0]["summary"] not in items[-1].text


@pytest.mark.feature("swarm-order-waiting-finding")
def test_the_same_task_is_not_repeated_in_a_day_or_while_it_stays_in_the_finding(
    store: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.swarm import ledger_events

    clock = [START / 1000]
    monkeypatch.setattr(ledger_events.time, "time", lambda: clock[0])
    inbox, lead = notice_box(store)
    shown = shown_tasks(store, "t1")
    ledger_events.findings_pass(inbox, store, SLUG, shown + shown)
    clock[0] += 25 * 3600
    ledger_events.findings_pass(inbox, store, SLUG, shown)
    assert len(inbox.pending_items(lead)) == 1
    ledger_events.findings_pass(inbox, store, SLUG, [])
    ledger_events.findings_pass(inbox, store, SLUG, shown)
    assert len(inbox.pending_items(lead)) == 2
    ledger_events.findings_pass(inbox, store, SLUG, [])
    clock[0] += 60
    changed = [
        {
            **shown[0],
            "id": "order-waiting/new-evidence",
            "summary": "same task with a changed verdict",
            "evidence": ["a focus elsewhere holds it"],
        }
    ]
    ledger_events.findings_pass(inbox, store, SLUG, changed)
    assert len(inbox.pending_items(lead)) == 2
    markers = list(store.redis.scan_iter(match=store.key(SLUG, "order-waiting-notified", "*")))
    assert len(markers) == 1
    assert 0 < store.redis.ttl(markers[0]) <= 86400


@pytest.mark.feature("swarm-order-waiting-finding")
def test_a_failed_notice_retries_without_losing_any_new_task(store: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import ledger_events

    inbox, lead = notice_box(store)
    shown = shown_tasks(store, "t1", "t2")
    send = inbox.send

    def fail(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("inbox unavailable")

    monkeypatch.setattr(inbox, "send", fail)
    with pytest.raises(RuntimeError, match="inbox unavailable"):
        ledger_events.findings_pass(inbox, store, SLUG, shown)
    monkeypatch.setattr(inbox, "send", send)
    ledger_events.findings_pass(inbox, store, SLUG, shown)
    [item] = inbox.pending_items(lead)
    assert all(one["summary"] in item.text for one in shown)


@pytest.mark.feature("swarm-order-waiting-finding")
def test_other_finding_kinds_keep_count_rise_notices(store: Any) -> None:
    from scripts.swarm import ledger_events

    inbox, lead = notice_box(store)
    shown = [{"id": "other/t1", "kind": "other", "subject": "t1", "summary": "old", "evidence": []}]
    ledger_events.findings_pass(inbox, store, SLUG, shown)
    ledger_events.findings_pass(inbox, store, SLUG, [{**shown[0], "subject": "t2"}])
    [item] = inbox.pending_items(lead)
    assert "other rose from 0 to 1" in item.text
