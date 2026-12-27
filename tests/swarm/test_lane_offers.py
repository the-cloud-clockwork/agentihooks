"""The hub's offers and the dispatcher's queue hand each free seat to the swarm lane furthest under its share."""

from pathlib import Path
from typing import Any, cast

import pytest

from scripts.doctor import loop, priming
from scripts.events import memory
from scripts.events.bus import Bus
from scripts.events.config import BusConfig, QueuePolicy
from scripts.feature_checks import swarm_lane_offer_split
from scripts.gates import log as gate_log
from scripts.swarm import capacity, dispatcher, fresh_proof, metrics, readiness, swarm_lanes
from scripts.swarm.ledger_client import LedgerClient
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from tests.store_double import StoreDouble

pytestmark = pytest.mark.unit

SLUG = "sw"
NOW = 1_800_000_000_000
WINDOW = BusConfig().dedupe_window_ms
LEASE_MS = 600_000

Task = dict[str, Any]


class Clock:
    now = NOW

    def __call__(self) -> int:
        return self.now


class Ledger:
    """A ledger export at one revision."""

    def __init__(self, document: dict[str, Any]) -> None:
        self.document = document

    def metadata(self, slug: str) -> dict[str, Any]:
        return {"_meta": {"rev": 1}}

    def state(self, slug: str) -> dict[str, Any]:
        return self.document


def task(task_id: str, number: int = 1, **fields: Any) -> Task:
    named = {"swarm_lane": number} if number != 1 else {}
    return {"id": task_id, "title": task_id, "phase": "p1", "state": "open", "lane": "eng", **named, **fields}


def lanes(**counts: int) -> list[Task]:
    """Open tasks by lane name and count: ``one=2, two=1`` is one1 and one2 in lane 1 and two1 in lane 2."""
    numbers = {"one": 1, "two": 2, "three": 3}
    return [task(f"{name}{n}", numbers[name]) for name, count in counts.items() for n in range(1, count + 1)]


def doc(tasks: list[Task], **extra: Any) -> dict[str, Any]:
    phases = [{"id": phase, "title": phase, "depends_on": []} for phase in ("p1", loop.FIX_PHASE)]
    return {"overview": "o", "tasks": tasks, "phases": phases, **extra}


def seated(store: RedisStore, count: int, number: int = 1, role: str = "eng", state: str = "working") -> list[Task]:
    """Agents of one role in one swarm lane, each on a claimed task of its own, and those tasks."""
    held = [task(f"held{number}-{n}", number, state="claimed") for n in range(count)]
    for n, row in enumerate(held):
        agent = AgentRecord(f"engineer@{number}-{n}", role, row["id"], state=state)
        store.put_agent(SLUG, agent)
        assert store.claim(SLUG, row["id"], agent.name, LEASE_MS)
    return held


def view(store: RedisStore, tasks: list[Task], **extra: Any) -> readiness.Snapshot:
    return readiness.Source(store, cast(LedgerClient, Ledger(doc(tasks, **extra)))).snapshot(SLUG)


def offered(found: readiness.Snapshot) -> list[str]:
    return [event.key for event in readiness.offers(found, NOW)]


def queued(bus: Bus, found: readiness.Snapshot) -> list[str]:
    queue, taken = bus.queue(readiness.queue_name(SLUG, "eng"), QueuePolicy()), list[str]()
    while (delivery := readiness.take(queue, found, 0)) is not None:
        delivery.ack()
        taken.append(delivery.event.key)
    return taken


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> RedisStore:
    monkeypatch.setattr(gate_log, "swarm_home", lambda: tmp_path)
    monkeypatch.setattr(metrics, "record", lambda *_: [])
    saved = RedisStore(StoreDouble())
    saved.create(SwarmConfig(SLUG, "/repo", max_eng=1, max_ci=1, autonomy="delegate", state="running"))
    return saved


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def bus(clock: Clock) -> memory.MemoryBus:
    return memory.open_bus(BusConfig(), clock=clock)


@pytest.mark.feature("swarm-lane-offer-split")
def test_with_every_task_in_lane_1_the_offers_and_the_queue_keep_their_order(store: RedisStore) -> None:
    tasks = [*seated(store, 6), task("low", rank="low"), task("a"), task("high", rank="high"), task("b")]
    found = view(store, tasks)
    assert offered(found) == ["high", "a", "b", "low"]
    assert dispatcher.queue(found.doc, "") == ["low", "a", "high", "b"]


@pytest.mark.feature("swarm-lane-offer-split")
def test_the_first_offer_is_the_head_of_the_lane_furthest_under_its_share(store: RedisStore) -> None:
    tasks = [*seated(store, 6), *lanes(one=2, two=2, three=2)]
    assert offered(view(store, tasks)) == ["two1", "two2", "three1", "three2", "one1", "one2"]


@pytest.mark.feature("swarm-lane-offer-split")
def test_the_share_of_a_lane_with_nothing_ready_goes_to_the_others_by_their_weights(store: RedisStore) -> None:
    first = offered(view(store, lanes(one=12, two=12)))[:8]
    assert [sum(name.startswith(lane) for name in first) for lane in ("one", "two")] == [6, 2]


@pytest.mark.feature("swarm-lane-offer-split")
def test_an_urgent_lane_1_task_is_offered_first_whatever_the_live_counts(store: RedisStore) -> None:
    tasks = [*seated(store, 6), *lanes(one=1, two=1), task("hot", rank="urgent")]
    found = view(store, tasks)
    assert offered(found) == ["hot", "two1", "one1"]
    assert _heads(store, tasks) == ["hot"]


@pytest.mark.feature("swarm-lane-offer-split")
def test_the_lane_1_dependency_of_a_lane_2_task_is_offered_as_lane_2_work(store: RedisStore) -> None:
    tasks = [*seated(store, 6), *lanes(one=1), task("below"), task("waiting", 2, depends_on=["below"])]
    assert offered(view(store, tasks)) == ["below", "one1"]


@pytest.mark.feature("swarm-lane-offer-split")
def test_a_changed_weight_is_read_on_the_next_pass(store: RedisStore) -> None:
    source = readiness.Source(store, cast(LedgerClient, Ledger(doc(lanes(one=3, two=3)))))
    assert offered(source.snapshot(SLUG))[:3] == ["one1", "two1", "one2"]
    store.update(SLUG, lane_weights=[10, 90, 0])
    assert offered(source.snapshot(SLUG))[:3] == ["two1", "one1", "two2"]


@pytest.mark.feature("swarm-lane-offer-split")
@pytest.mark.parametrize("role, state", [("eng", "finished"), ("eng", "ended"), ("slave", "working")])
def test_an_ended_agent_and_a_seat_that_is_no_worker_hold_no_share(store: RedisStore, role: str, state: str) -> None:
    tasks = [*seated(store, 6, role=role, state=state), *lanes(one=1, two=1)]
    assert offered(view(store, tasks)) == ["one1", "two1"]


@pytest.mark.feature("swarm-lane-offer-split")
@pytest.mark.parametrize("role", ["eng", "ci", "plan", "review"])
def test_every_worker_role_counts_for_the_share_of_its_lane(store: RedisStore, role: str) -> None:
    tasks = [*seated(store, 6, role=role), *lanes(one=1), task("two1", 2, lane="ci")]
    assert offered(view(store, tasks)) == ["two1", "one1"]


@pytest.mark.feature("swarm-lane-offer-split")
def test_a_waiting_offer_moves_behind_the_lane_now_further_under_its_share(
    store: RedisStore, bus: Bus, clock: Clock
) -> None:
    ready = lanes(one=2, two=2)
    readiness.publish(bus, view(store, ready), clock.now)
    clock.now += WINDOW
    found = view(store, [*seated(store, 6), *ready])
    readiness.publish(bus, found, clock.now)
    clock.now += WINDOW
    assert readiness.publish(bus, found, clock.now) == []
    assert queued(bus, found) == offered(found) == ["two1", "two2", "one1", "one2"]


@pytest.mark.feature("swarm-lane-offer-split")
def test_offers_of_one_lane_and_class_never_move_behind_each_other(store: RedisStore) -> None:
    focus = [{"verb": "focus", "target": f"tasks/{name}"} for name in ("one1", "one2")]
    found = view(store, lanes(one=2, two=1), freezes=focus)
    one1, one2 = (readiness.offer(found.rows[name], found, NOW - WINDOW) for name in ("one1", "one2"))
    assert readiness.behind([one2, one1], [], found, NOW) == set()


@pytest.mark.feature("swarm-lane-offer-split")
def test_no_change_of_the_shares_withdraws_a_live_claim(store: RedisStore, bus: Bus, clock: Clock) -> None:
    held, ready = seated(store, 6), lanes(one=2, two=2, three=2)
    before = [(agent.name, agent.task, agent.state) for agent in store.agents(SLUG)]
    for weights in ([60, 20, 20], [10, 45, 45], [10, 0, 90]):
        store.update(SLUG, lane_weights=weights)
        found = view(store, [*held, *ready])
        readiness.publish(bus, found, clock.now)
        _heads(store, [*held, *ready])
        clock.now += WINDOW
    assert [(agent.name, agent.task, agent.state) for agent in store.agents(SLUG)] == before
    assert [store.claimant(SLUG, row["id"]) for row in held] == [name for name, _, _ in before]


@pytest.mark.feature("swarm-lane-offer-split")
def test_the_dispatcher_heads_and_the_capacity_order_agree_with_the_offers(store: RedisStore) -> None:
    tasks = [*seated(store, 6), *lanes(one=2, two=2, three=2)]
    expected = offered(view(store, tasks))
    assert [row["id"] for row in capacity.ready_work(SLUG, store, doc(tasks))[1]["eng"]] == expected
    waiters = [task(f"after-{row['id']}", row.get("swarm_lane", 1), depends_on=[row["id"]]) for row in tasks[6:]]
    assert _heads(store, [*tasks, *waiters]) == ["two1"]


@pytest.mark.feature("swarm-lane-offer-split")
def test_a_high_rank_in_one_lane_does_not_outrank_the_share_of_another(store: RedisStore) -> None:
    stamps = {"_meta": {"stamps": {"tasks/top/rank": {"by": "operator"}}}}
    tasks = [*seated(store, 6), task("top", rank="high"), task("one1", branch="resumed"), *lanes(two=1)]
    assert offered(view(store, tasks, **stamps)) == ["two1", "top", "one1"]
    ready = capacity.ready_work(SLUG, store, doc(tasks, **stamps))[1]["eng"]
    assert [row["id"] for row in ready] == ["two1", "top", "one1"]


@pytest.mark.feature("swarm-lane-offer-split")
def test_below_delegate_the_proposals_follow_the_shares(store: RedisStore) -> None:
    tasks = [*seated(store, 6), *lanes(one=1, two=1)]
    tasks += [task("after-one", depends_on=["one1"]), task("after-two", 2, depends_on=["two1"])]
    config = store.update(SLUG, autonomy="assist")
    found = dispatcher.rank_gather(SLUG, config, store, doc(tasks), NOW)
    assert [step[2] for step in dispatcher.rank_plan(found)["steps"]] == ["two1", "one1"]


@pytest.mark.feature("swarm-lane-offer-split")
def test_the_doctor_fix_phase_keeps_its_place(store: RedisStore) -> None:
    store.update(SLUG, template=priming.TEMPLATE)
    fix = task("fix", phase=loop.FIX_PHASE)
    tasks = [*seated(store, 6), fix, *lanes(one=1, two=2)]
    found = view(store, tasks)
    assert offered(found) == ["fix", "two1", "two2", "one1"]
    ready = capacity.ready_work(SLUG, store, doc(tasks))[1]["eng"]
    assert ready[0]["id"] == "fix"


@pytest.mark.feature("swarm-lane-offer-split")
def test_a_weight_changed_during_a_rank_pass_changes_its_authority(store: RedisStore) -> None:
    before = dispatcher.authority(store.config(SLUG), {})
    assert dispatcher.authority(store.update(SLUG, lane_weights=[50, 30, 20]), {}) != before


@pytest.mark.feature("swarm-lane-offer-split")
def test_blocked_work_ahead_in_a_lane_does_not_push_its_ready_task_back(store: RedisStore) -> None:
    blocked = [task(f"blocked{n}", 2, depends_on=["held1-0"]) for n in range(4)]
    chained = [task(f"next{n}", 2, depends_on=[row["id"]]) for n, row in enumerate(blocked)]
    tasks = [*seated(store, 6), *blocked, *chained, *lanes(one=2, two=1)]
    expected = offered(view(store, tasks))
    assert expected == ["two1", "one1", "one2"]
    assert [row["id"] for row in capacity.ready_work(SLUG, store, doc(tasks))[1]["eng"]] == expected


@pytest.mark.feature("swarm-lane-offer-split")
def test_a_lane_with_only_blocked_work_leaves_the_claim_bands_as_they_were(store: RedisStore) -> None:
    tasks = [task("a"), task("hot", rank="urgent"), task("waiting", 2, depends_on=["held1-0"]), *seated(store, 1)]
    found, held = doc(tasks), [row for row in tasks if row["state"] == "claimed"]
    key = dispatcher.claim_key(store.config(SLUG), found, [row["id"] for row in held])
    assert key is not None
    assert [key(row)[0] for row in tasks[:2]] == [2, 0]


@pytest.mark.feature("swarm-lane-offer-split")
def test_an_urgent_follow_up_no_operator_lifts_stays_last_in_its_lane(store: RedisStore) -> None:
    tasks = [task("follow", rank="urgent", follow_up=True), *lanes(one=1, two=1)]
    assert offered(view(store, tasks)) == ["one1", "two1", "follow"]
    ready = capacity.ready_work(SLUG, store, doc(tasks))[1]["eng"]
    assert [row["id"] for row in ready] == ["one1", "two1", "follow"]


@pytest.mark.feature("swarm-lane-offer-split")
@pytest.mark.parametrize(
    ("module", "broken", "stand_in"),
    [
        (swarm_lanes, "", None),
        (swarm_lanes, "interleave", lambda tasks, *_: list(tasks)),
        (swarm_lanes, "held_tasks", lambda agents: ()),
        (dispatcher, "_dealt", lambda lined, *_: lined),
    ],
)
def test_the_registered_check_passes_and_fails_once_the_order_ignores_the_shares(
    monkeypatch: pytest.MonkeyPatch, module: Any, broken: str, stand_in: Any
) -> None:
    assert fresh_proof.CHECKS["swarm-lane-offer-split"] is swarm_lane_offer_split.dealt
    if broken:
        monkeypatch.setattr(module, broken, stand_in)
    assert swarm_lane_offer_split.dealt() is (broken == "")


def _heads(store: RedisStore, tasks: list[Task]) -> list[str]:
    """The tasks one rank pass puts at the engineer head, computed from the copy the tick hands its worker."""
    config = store.config(SLUG)
    found = dispatcher.rank_gather(SLUG, config, store, doc(tasks), NOW, resolved=True)
    plan = dispatcher.rank_plan(dispatcher.rank_payload(found))
    return [step[2] for step in plan["steps"] if step[:2] == (dispatcher.ENTERS, "eng")]
