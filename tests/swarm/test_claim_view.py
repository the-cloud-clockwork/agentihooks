import json
from typing import Any

import pytest

from scripts.swarm import freeze, preempt, profile_first, readiness, seat_spawn, timing
from scripts.swarm import tick as tick_module
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from scripts.tick.steps import claims
from tests.swarm import test_tick

pytestmark = pytest.mark.unit
store = test_tick.store
FakeLedger, FakeRuntime = test_tick.FakeLedger, test_tick.FakeRuntime


def ledger():
    return FakeLedger(
        [
            {"id": "t1", "lane": "eng", "territory": ["a"]},
            {"id": "t2", "lane": "eng", "territory": ["a"]},
            {"id": "t3", "lane": "ci", "territory": ["a"]},
            {"id": "t4", "lane": "eng"},
            {"id": "t5", "lane": "ci"},
        ]
    )


def ids(found):
    return [task["id"] for task in found]


def test_ready_in_order_reads_the_same_tasks_from_a_prebuilt_claim_view(store):
    rows = ledger()
    doc = rows.state("sw")
    claims = tick_module.claim_view("sw", store, rows.rows, doc)
    assert ids(tick_module.ready_in_order("sw", store, rows.rows, doc, "eng", claims=claims)) == ["t1", "t4", "t2"]
    assert ids(tick_module.ready_in_order("sw", store, rows.rows, doc, "ci", claims=claims)) == ["t3", "t5"]
    assert ids(tick_module.ready_in_order("sw", store, rows.rows, doc, "eng")) == ["t1", "t4", "t2"]
    assert ids(tick_module.ready_in_order("sw", store, rows.rows, doc, "ci")) == ["t3", "t5"]


@pytest.mark.feature("swarm-followup-back-of-queue")
def test_claim_view_waits_for_a_focused_followup_with_a_missing_dependency(store: RedisStore) -> None:
    rows = FakeLedger([{"id": "follow", "lane": "eng", "rank": "urgent", "follow_up": True, "depends_on": ["ghost"]}])
    doc = rows.state("sw")
    doc["freezes"] = [{"verb": "focus", "target": "tasks/follow", "by": "operator"}]
    claims = tick_module.claim_view("sw", store, rows.rows, doc)
    assert claims.view.admitted == frozenset({"follow", "ghost"})
    assert tick_module.ready_in_order("sw", store, rows.rows, doc, "eng", claims=claims) == []


@pytest.mark.feature("swarm-followup-back-of-queue")
def test_the_claim_view_reads_operator_rank_pins_from_the_document(store: RedisStore) -> None:
    rows = FakeLedger(
        [{"id": "planned", "lane": "eng"}, {"id": "follow", "lane": "eng", "rank": "urgent", "follow_up": True}]
    )
    found = claims.claim_view("sw", store, rows.rows, rows.state("sw"))
    assert ids(found.ordered) == ["follow", "planned"]


@pytest.mark.feature("swarm-claim-order")
def test_the_claim_view_orders_the_tasks_of_the_swarm_fix_phase_first(
    store: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[str] = []

    def fix_phase(config: SwarmConfig) -> str:
        asked.append(config.slug)
        return "fix"

    monkeypatch.setattr(freeze, "fix_phase", fix_phase)
    rows = FakeLedger([{"id": "t1", "phase": "build"}, {"id": "t2", "phase": "fix"}, {"id": "t3", "phase": "build"}])
    found = claims.claim_view("sw", store, rows.rows, rows.state("sw"))
    assert ids(found.ordered) == ["t2", "t1", "t3"]
    assert asked == ["sw"]


def test_placement_times_each_task_decision_and_refusal(store, capsys):
    task = {"id": "t1", "lane": "eng"}
    with timing.tick("sw"):
        found, waits = profile_first.placeable("sw", store.config("sw"), store, FakeRuntime(), "eng", [task], 1)
    rows = [json.loads(line) for line in capsys.readouterr().err.splitlines() if line.startswith("{")]
    steps = [row["step"] for row in rows if row.get("event") == "swarm_tick_step" and row["phase"] == "finished"]
    assert steps == [timing.named(profile_first.decided), timing.named(seat_spawn.placed_elsewhere)]
    assert (ids(found), waits) == (["t1"], [])


@pytest.mark.feature("swarm-preempt-claim-view-once-per-pass")
def test_a_preempt_pass_builds_one_claim_view_for_every_full_lane(store: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    owned, calls, read = tick_module._owned_tasks, [], []
    monkeypatch.setattr(tick_module, "_owned_tasks", lambda *args: calls.append(args) or owned(*args))
    rows = ledger()
    doc = rows.state("sw")
    for name, lane in (("e1", "eng"), ("e2", "eng"), ("c1", "ci")):
        store.put_agent("sw", AgentRecord(name, lane, f"held-{name}"))

    def ready(*args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        found = tick_module.ready_in_order(*args, **kwargs)
        read.append((args, kwargs["claims"], ids(found)))
        return found

    seats = preempt.Seats(
        rows.rows, lambda *a: False, lambda *a: True, ready, preempt.Placement(), tick_module.claim_view
    )
    preempt.run("sw", store.config("sw"), store, doc, 1, seats)
    assert calls == [("sw", store)]
    assert [args[4] for args, _, _ in read] == ["eng", "ci"]
    assert read[0][1] is read[1][1]
    monkeypatch.setattr(tick_module, "_owned_tasks", owned)
    assert [ids(tick_module.ready_in_order(*args)) for args, _, _ in read] == [found for _, _, found in read]
    assert all(found for _, _, found in read)


def test_claim_view_asks_the_store_only_for_tasks_the_cheap_checks_do_not_already_hold(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    held_ids = [f"held{i}" for i in range(5)]
    rows = FakeLedger(
        [{"id": "ready1", "lane": "eng"}, {"id": "blocker", "lane": "eng"}]
        + [{"id": task_id, "lane": "eng", "depends_on": ["blocker"]} for task_id in held_ids]
    )
    doc = rows.state("sw")
    assert store.claim("sw", "held0", "someone", 60_000)

    asked: list[set[str]] = []
    real_claimed = store.claimed

    def spy(slug: str, task_ids: list[str]) -> set[str]:
        asked.append(set(task_ids))
        return real_claimed(slug, task_ids)

    monkeypatch.setattr(store, "claimed", spy)
    found = claims.claim_view("sw", store, rows.rows, doc)

    assert asked == [{"ready1", "blocker"}]
    assert found.view.claimed("held0") is True
    assert found.view.claimed("ready1") is False


def test_claim_view_still_reads_a_live_claim_once_a_dependency_lands_mid_pass(store: RedisStore) -> None:
    rows = FakeLedger([{"id": "waiting", "lane": "eng", "depends_on": ["blocker"]}, {"id": "blocker", "lane": "eng"}])
    doc = rows.state("sw")
    assert store.claim("sw", "waiting", "someone", 60_000)
    found = claims.claim_view("sw", store, rows.rows, doc)
    view, task = found.view, rows.rows["waiting"]
    assert readiness.ready(task, view.rows, view.doc, view.graph, view.fix, slug="sw") is False

    rows.rows["blocker"]["state"] = "done"

    assert readiness.ready(task, view.rows, view.doc, view.graph, view.fix, slug="sw") is True
    assert view.claimed("waiting") is True
    assert readiness.claimable(task, "eng", view) is False
