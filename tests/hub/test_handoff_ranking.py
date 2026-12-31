import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.hub import registry
from scripts.swarm import swarm_priority
from tests.hub.test_admission import SLUG, ask, rig, task
from tests.hub.test_admission_swarm_cap import execution, refuse_long_replies, waiting_handoffs

pytestmark = pytest.mark.feature("hub-admission-swarm-max-agents")
_fixtures = rig


def ranker(rig: SimpleNamespace) -> Any:
    from scripts.hub.handoff_ranking import HandoffRanking

    return HandoffRanking(
        store=rig.store,
        ledger=rig.ledger,
        source=rig.admitter.source,
        clock=rig.admitter.clock,
        view=rig.admitter.view,
    )


@pytest.mark.feature("hub-admission-swarm-max-agents")
def test_a_ranking_decision_reuses_its_agents_and_the_next_decision_reads_again(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.store.update(SLUG, max_agents=4)
    waiting_handoffs(rig, 1)
    swarm_priority.publish(rig.store, SLUG, [{"task": "h000", "lane": "eng", "at": 5_000}], 7_000)
    agents = Mock(wraps=rig.store.execution_registry.agents)
    monkeypatch.setattr(rig.store.execution_registry, "agents", agents)
    judge = swarm_priority.hold
    listings: list[int] = []

    def hold(*args: Any, **kwargs: Any) -> str:
        before = agents.call_count
        result = judge(*args, **kwargs)
        listings.append(agents.call_count - before)
        return result

    monkeypatch.setattr(swarm_priority, "hold", hold)
    assert rig.admitter.admit(SLUG, ask()) == {"held": "place kept for waiting handoff h000"}
    before = agents.call_count
    rig.store.clear_handoff(SLUG, "h000")
    assert rig.admitter.admit(SLUG, ask())["hive"] == "hive-a"
    assert agents.call_count > before
    assert listings == [0, 0]


@pytest.mark.feature("hub-admission-swarm-max-agents")
def test_admission_with_two_thousand_tasks_and_eighteen_hundred_handoffs_reads_only_kept_ranks(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    rig.store.update(SLUG, max_agents=4)
    waiting_handoffs(rig, 1_800)
    rig.found["tasks"].extend(task(f"new{number}") for number in range(198))
    assert len(rig.found["tasks"]) == 2_000
    swarm_priority.publish(rig.store, SLUG, [{"task": "h000", "lane": "eng", "at": 5_000}], 7_000)
    select = Mock(wraps=rig.ledger.tasks_where)
    judge = Mock(wraps=rig.ledger.focus_verdicts)
    monkeypatch.setattr(rig.ledger, "tasks_where", select)
    monkeypatch.setattr(rig.ledger, "focus_verdicts", judge)

    assert rig.admitter.admit(SLUG, ask()) == {"held": "place kept for waiting handoff h000"}

    assert all(call.kwargs.get("states") == ("claimed", "pr") for call in select.call_args_list)
    assert all(call.args == (SLUG, "tasks/t1") for call in judge.call_args_list)
    assert "handoff ranking not read" not in capsys.readouterr().err


@pytest.mark.parametrize("age", [0, 60_001, 120_000])
@pytest.mark.feature("hub-admission-swarm-max-agents")
def test_a_kept_handoff_ranking_remains_usable_for_two_minutes(rig: SimpleNamespace, age: int) -> None:
    rig.store.update(SLUG, max_agents=4)
    waiting_handoffs(rig, 1)
    swarm_priority.publish(rig.store, SLUG, [{"task": "h000", "lane": "eng", "at": 5_000}], 7_000 - age)

    assert rig.admitter.admit(SLUG, ask()) == {"held": "place kept for waiting handoff h000"}


@pytest.mark.parametrize(
    "saved",
    [
        None,
        "{",
        json.dumps({"at": -113_001, "tasks": []}),
        json.dumps({"at": 7_000, "tasks": [None]}),
        json.dumps({"at": 7_000, "tasks": [{"task": "h000"}]}),
    ],
)
@pytest.mark.feature("hub-admission-swarm-max-agents")
def test_admission_continues_with_one_line_when_kept_ranks_are_missing_old_or_unreadable(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], saved: str | None
) -> None:
    rig.store.update(SLUG, max_agents=4)
    if saved is not None:
        rig.store.redis.set(rig.store.key(SLUG, swarm_priority.READY), saved)
    ranking = Mock(side_effect=AssertionError("admission performed ranking"))
    monkeypatch.setattr(rig.admitter.view, "handoffs", ranking)

    assert rig.admitter.admit(SLUG, ask())["hive"] == "hive-a"

    ranking.assert_not_called()
    logged = [line for line in capsys.readouterr().err.splitlines() if "handoff ranking not read" in line]
    assert len(logged) == 1
    assert "kept ranking" in logged[0]


@pytest.mark.feature("hub-admission-swarm-max-agents")
def test_background_ranking_is_bounded_and_admissions_do_not_refresh_it(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.store.update(SLUG, max_agents=4)
    waiting_handoffs(rig, 1_800)
    rig.found["tasks"].extend(task(f"new{number}") for number in range(198))
    refuse_long_replies(rig, monkeypatch, 100)
    refresh = ranker(rig)
    refresh.poll()
    saved = rig.store.redis.get(rig.store.key(SLUG, swarm_priority.READY))
    assert len(json.loads(saved)["tasks"]) == 1_800
    select = Mock(wraps=rig.ledger.tasks_where)
    monkeypatch.setattr(rig.ledger, "tasks_where", select)

    assert rig.admitter.admit(SLUG, ask()) == {"held": "place kept for waiting handoff h000"}
    refresh.poll()
    assert all(call.kwargs.get("states") == ("claimed", "pr") for call in select.call_args_list)


@pytest.mark.feature("hub-admission-swarm-max-agents")
def test_legacy_cleanup_only_removes_finished_handoffs_and_runs_once(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.store.update(SLUG, max_agents=4)
    waiting_handoffs(rig, 320)
    for row in rig.found["tasks"]:
        if row["id"].startswith("h"):
            row["state"] = "done" if row["id"] != "h000" else "open"
    refuse_long_replies(rig, monkeypatch, 100)
    ranker(rig).poll()
    envelopes = rig.store.handoff_envelopes(SLUG, [f"h{number:03}" for number in range(320)])
    assert {task for task, envelope in envelopes.items() if envelope is not None} == {"h000"}
    assert rig.store.handoff(SLUG, "h001") == ""
    assert rig.store.handoff(SLUG, "h000") == "handoff"
    rig.store.put_handoff(SLUG, "h001", "late record", envelope={"reason": "quota"})

    ranker(rig).poll()

    assert rig.store.handoff(SLUG, "h001") == "late record"


@pytest.mark.feature("hub-admission-swarm-max-agents")
def test_a_failed_background_read_keeps_the_last_successful_ranking(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    rig.store.update(SLUG, max_agents=4)
    waiting_handoffs(rig, 1)
    swarm_priority.publish(rig.store, SLUG, [{"task": "h000", "lane": "eng", "at": 5_000}], 6_000)
    saved = rig.store.redis.get(rig.store.key(SLUG, swarm_priority.READY))
    monkeypatch.setattr(rig.admitter.view, "handoffs", Mock(side_effect=RuntimeError("ledger unavailable")))

    ranker(rig).poll()

    assert rig.store.redis.get(rig.store.key(SLUG, swarm_priority.READY)) == saved
    assert capsys.readouterr().err.count("handoff ranking refresh failed") == 1


@pytest.mark.feature("hub-admission-swarm-max-agents")
def test_a_completed_handoff_in_kept_ranks_never_holds_new_work(rig: SimpleNamespace) -> None:
    rig.store.update(SLUG, max_agents=4)
    waiting_handoffs(rig, 1)
    swarm_priority.publish(rig.store, SLUG, [{"task": "h000", "lane": "eng", "at": 5_000}], 7_000)
    rig.store.clear_handoff(SLUG, "h000")

    assert rig.admitter.admit(SLUG, ask())["hive"] == "hive-a"


@pytest.mark.feature("hub-admission-swarm-max-agents")
def test_the_ranking_reactor_has_singleton_ownership() -> None:
    from scripts.events.config import BusConfig
    from scripts.events.memory import open_bus

    bus: Any = open_bus(BusConfig())
    try:
        configured = registry.configured(bus)
        reactor = next(reactor for reactor in configured if reactor.name == "handoff-ranking")
        assert reactor.singleton
        assert reactor.poll is not None
        assert reactor.name in configured.detached
    finally:
        bus.close()


@pytest.mark.feature("hub-admission-swarm-max-agents")
@pytest.mark.parametrize("blocked_by", ["", "capacity", "expert", "expert-spare", "master", "slave"])
def test_retiring_kept_handoff_ordering_preserves_capacity_and_class_priority(
    rig: SimpleNamespace, blocked_by: str
) -> None:
    from scripts import seat_priority
    from scripts.swarm import hold_expiry

    rig.store.update(SLUG, max_agents=4)
    waiting_handoffs(rig, 1)
    swarm_priority.publish(rig.store, SLUG, [{"task": "h000", "lane": "eng", "at": 5_000}], 7_000)
    spec = hold_expiry.HOLDS["swarm_priority.hold"]
    assert (spec.metric, spec.direction, spec.read) == ("median_hours_open", hold_expiry.DOWN, hold_expiry.GITHUB)
    hold_expiry.evaluate(rig.store.redis, 0, lambda metric, since, until: 1.0, {spec.name: spec})
    hold_expiry.evaluate(rig.store.redis, hold_expiry.WINDOW_MS, lambda metric, since, until: 1.0, {spec.name: spec})
    assert not hold_expiry.live(rig.store.redis, spec.name)
    if blocked_by == "capacity":
        rig.store.update(SLUG, max_agents=1)
        execution(rig, "eng", "working", "hive-b")
    if blocked_by in ("expert", "expert-spare", "master", "slave"):
        if blocked_by != "expert-spare":
            rig.store.update(SLUG, max_agents=1)
        seat_priority.remember(
            rig.store.redis,
            f"swarm:{SLUG}",
            seat_priority.Request("first", "expert" if blocked_by.startswith("expert") else blocked_by),
            "awaiting a place",
        )
    held = swarm_priority.hold(rig.store, SLUG, seat_priority.Request("worker", "eng"), 7_000, "t1")
    if blocked_by in ("master", "slave"):
        assert f"waiting {blocked_by}" in held
    elif blocked_by == "capacity":
        assert held == "1 of 1 agents in the swarm"
    else:
        assert held == ""


@pytest.mark.feature("hub-admission-swarm-max-agents")
def test_ranking_import_accepts_an_injected_readiness_source(monkeypatch: pytest.MonkeyPatch) -> None:
    import runpy

    from scripts.swarm import readiness

    monkeypatch.setattr(readiness, "Source", lambda: None)
    loaded = runpy.run_module("scripts.hub.handoff_ranking")
    assert loaded["HandoffRanking"]().reactor().name == "handoff-ranking"


@pytest.mark.parametrize("producer", ["hub", "tick"])
@pytest.mark.feature("hub-admission-swarm-max-agents")
def test_an_ordered_focused_worker_precedes_older_handoffs(rig: SimpleNamespace, producer: str) -> None:
    rig.store.update(SLUG, max_agents=4)
    waiting_handoffs(rig, 2)
    rig.found["tasks"][0]["ordered"] = {"at": 6_000}
    rig.found["freezes"] = [{"verb": "focus", "target": "lane:eng", "by": "operator", "at": 1}]
    if producer == "hub":
        ranker(rig).poll()
    else:
        swarm_priority.refresh(rig.store, rig.admitter.source.snapshot(SLUG), 7_000)

    kept = json.loads(rig.store.redis.get(rig.store.key(SLUG, swarm_priority.READY)))["tasks"]
    assert [row["task"] for row in kept] == ["t1", "h000", "h001"]
    assert rig.admitter.admit(SLUG, ask()).get("held") is None


@pytest.mark.feature("hub-admission-swarm-max-agents")
def test_a_handoff_waits_for_ordered_focused_work_after_the_class_decision(rig: SimpleNamespace) -> None:
    from scripts import seat_priority

    rig.store.update(SLUG, max_agents=1)
    waiting_handoffs(rig, 1)
    rig.found["tasks"][0]["ordered"] = {"at": 6_000}
    rig.found["freezes"] = [{"verb": "focus", "target": "lane:eng", "by": "operator", "at": 1}]
    ranker(rig).poll()
    worker = seat_priority.Request("worker", "eng")
    assert swarm_priority.hold(rig.store, SLUG, worker, 7_000, "h000") == "place kept for ordered focused task t1"
    expert = seat_priority.Request("expert", "expert")
    assert swarm_priority.hold(rig.store, SLUG, expert, 7_000, "expert") == ""
    seat_priority.remember(rig.store.redis, f"swarm:{SLUG}", expert, "expert awaiting a place")
    assert swarm_priority.hold(rig.store, SLUG, worker, 7_000, "t1") == ""
    master = seat_priority.Request("master", "master")
    seat_priority.remember(rig.store.redis, f"swarm:{SLUG}", master, "master awaiting a place")
    assert "waiting master" in swarm_priority.hold(rig.store, SLUG, worker, 7_000, "t1")
    rig.store.update(SLUG, max_agents=2)
    assert swarm_priority.hold(rig.store, SLUG, worker, 7_000, "t1") == ""


@pytest.mark.parametrize("missing", ["order", "focus"])
@pytest.mark.feature("hub-admission-swarm-max-agents")
def test_a_worker_needs_both_an_order_and_focus_to_precede_handoffs(rig: SimpleNamespace, missing: str) -> None:
    rig.store.update(SLUG, max_agents=4)
    waiting_handoffs(rig, 2)
    if missing != "order":
        rig.found["tasks"][0]["ordered"] = {"at": 6_000}
    if missing != "focus":
        rig.found["freezes"] = [{"verb": "focus", "target": "lane:eng", "by": "operator", "at": 1}]
    ranker(rig).poll()

    kept = json.loads(rig.store.redis.get(rig.store.key(SLUG, swarm_priority.READY)))["tasks"]
    assert [row["task"] for row in kept] == ["h000", "h001"]
    assert rig.admitter.admit(SLUG, ask()) == {"held": "place kept for waiting handoff h000"}


@pytest.mark.parametrize("state", ["done", "claimed"])
@pytest.mark.feature("hub-admission-swarm-max-agents")
def test_unavailable_ordered_focused_work_does_not_displace_a_waiting_handoff(rig: SimpleNamespace, state: str) -> None:
    rig.store.update(SLUG, max_agents=4)
    waiting_handoffs(rig, 1)
    rig.found["tasks"][0].update(ordered={"at": 6_000}, state=state)
    rig.found["freezes"] = [{"verb": "focus", "target": "lane:eng", "by": "operator", "at": 1}]
    ranker(rig).poll()

    kept = json.loads(rig.store.redis.get(rig.store.key(SLUG, swarm_priority.READY)))["tasks"]
    assert [row["task"] for row in kept] == ["h000"]


@pytest.mark.feature("hub-admission-swarm-max-agents")
def test_focused_worker_ranking_reads_the_paged_focus_collection(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import ledger_client
    from tests.swarm.test_ledger_client_task import served

    rows = [{"id": "t1", "lane": "eng", "state": "open", "verdict": "claimable"}]
    reads = served(monkeypatch, rows)
    assert ledger_client.LedgerClient().focus_tasks(SLUG, "lane:eng") == rows
    assert reads == [(SLUG, "focus/lane:eng/tasks", True)]


@pytest.mark.feature("hub-admission-swarm-max-agents")
def test_focused_worker_ranking_batches_task_reads_and_keeps_each_worker_once(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.store.update(SLUG, max_agents=4)
    waiting_handoffs(rig, 180)
    for row in rig.found["tasks"]:
        if row["id"] in {"t1", "h001"}:
            row["ordered"] = {"at": 6_000}
    rig.found["freezes"] = [
        {"verb": "focus", "target": "lane:eng", "by": "operator", "at": 1},
        {"verb": "focus", "target": "tasks/h001", "by": "operator", "at": 2},
    ]
    refuse_long_replies(rig, monkeypatch, 100)
    select = Mock(wraps=rig.ledger.tasks_where)
    monkeypatch.setattr(rig.ledger, "tasks_where", select)
    ranker(rig).poll()

    kept = json.loads(rig.store.redis.get(rig.store.key(SLUG, swarm_priority.READY)))["tasks"]
    assert [row["task"] for row in kept[:3]] == ["h001", "t1", "h000"]
    assert len(kept) == 181
    assert all(len(call.kwargs.get("ids", [])) <= 100 for call in select.call_args_list)


@pytest.mark.feature("hub-admission-swarm-max-agents")
def test_a_ranking_pass_reads_focused_tasks_and_phases_in_groups(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.store.update(SLUG, max_agents=4)
    waiting_handoffs(rig, 1)
    focused = [f"f{number:03}" for number in range(150)]
    rig.found["phases"] = [{"id": "p1", "title": "build", "depends_on": []}]
    rig.found["tasks"] += [{**task(name), "ordered": {"at": 6_000 + at}} for at, name in enumerate(focused)]
    rig.found["tasks"].append({**task("under"), "phase": "p1", "ordered": {"at": 7_000}})
    rig.found["freezes"] = [
        {"verb": "focus", "target": target, "by": "operator", "at": 1}
        for target in (*(f"tasks/{name}" for name in focused), "tasks/gone", "phases/p1")
    ]
    single, select = Mock(wraps=rig.ledger.focus_tasks), Mock(wraps=rig.ledger.tasks_where)
    monkeypatch.setattr(rig.ledger, "focus_tasks", single)
    monkeypatch.setattr(rig.ledger, "tasks_where", select)
    ranker(rig).poll()

    kept = json.loads(rig.store.redis.get(rig.store.key(SLUG, swarm_priority.READY)))["tasks"]
    assert [row["task"] for row in kept] == [*focused, "under", "h000"]
    assert single.call_count == 0
    phases = [call.kwargs["phases"] for call in select.call_args_list if "phases" in call.kwargs]
    assert phases == [["p1"]]
    assert select.call_count < 12


@pytest.mark.feature("hub-admission-swarm-max-agents")
def test_a_ranking_pass_asks_one_by_one_only_for_targets_that_are_no_task_or_phase(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.store.update(SLUG, max_agents=4)
    waiting_handoffs(rig, 2)
    for row in rig.found["tasks"]:
        if row["id"] in {"t1", "h001"}:
            row["ordered"] = {"at": 6_000}
    rig.found["freezes"] = [
        {"verb": "focus", "target": "lane:eng", "by": "operator", "at": 1},
        {"verb": "focus", "target": "tasks/h001", "by": "operator", "at": 2},
    ]
    single, select = Mock(wraps=rig.ledger.focus_tasks), Mock(wraps=rig.ledger.tasks_where)
    monkeypatch.setattr(rig.ledger, "focus_tasks", single)
    monkeypatch.setattr(rig.ledger, "tasks_where", select)
    ranker(rig).poll()

    kept = json.loads(rig.store.redis.get(rig.store.key(SLUG, swarm_priority.READY)))["tasks"]
    assert [row["task"] for row in kept] == ["h001", "t1", "h000"]
    assert [call.args for call in single.call_args_list] == [(SLUG, "lane:eng")]
    assert all(call.kwargs.get("ids") for call in select.call_args_list if call.kwargs.get("states") == ("open",))
