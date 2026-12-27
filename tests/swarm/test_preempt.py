import json
from dataclasses import dataclass, field
from typing import Any

import pytest

from scripts.inbox.store import InboxStore
from scripts.swarm import preempt
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig

SLUG = "sw"


@pytest.fixture
def store():
    from tests.store_double import StoreDouble

    s = RedisStore(StoreDouble())
    s.create(SwarmConfig(SLUG, "/repo", max_eng=2, max_ci=1))
    return s


def holder(name, task, started_at=0, lane="eng"):
    return AgentRecord(name, lane, task, started_at=started_at)


def asks(store, name):
    return [item for item in InboxStore(store.redis).open_items(name) if item.ref.startswith(f"{preempt.REF}:")]


ROWS = {
    "t1": {"id": "t1", "rank": "high", "state": "claimed"},
    "t2": {"id": "t2", "state": "claimed"},
    "t3": {"id": "t3", "rank": "urgent", "state": "open"},
    "t4": {"id": "t4", "rank": "urgent", "state": "open"},
}
HOLDERS = [holder("e1", "t1"), holder("e2", "t2")]


def doc(*freezes, phases=()):
    return {"tasks": list(ROWS.values()), "phases": list(phases), "freezes": list(freezes)}


def full(*ready, holders=HOLDERS):
    return {"eng": ([ROWS[t] for t in ready], list(holders))}


def test_a_task_seen_waiting_the_first_time_asks_nobody(store):
    assert preempt.step(SLUG, store, ROWS, doc(), full("t3"), 1) == []
    assert asks(store, "e1") == asks(store, "e2") == []


def test_a_task_still_waiting_asks_the_lowest_ranked_holder_once_naming_both_tasks(store: RedisStore) -> None:
    preempt.step(SLUG, store, ROWS, doc(), full("t3"), 1)
    actions = preempt.step(SLUG, store, ROWS, doc(), full("t3"), 2)
    sent = asks(store, "e2")
    assert len(sent) == 1 and asks(store, "e1") == []
    assert sent[0].task == "t2" and sent[0].sender == preempt.SENDER
    assert sent[0].text == preempt.TEXT.format(slug=SLUG, waiting="t3", lane="eng", task="t2")
    assert [action.split(" decision=", 1)[0] for action in actions] == [
        f"asked e2 to hand off task t2 for urgent task t3 as message {sent[0].id}"
    ]
    assert preempt.step(SLUG, store, ROWS, doc(), full("t3"), 3) == []
    assert len(asks(store, "e2")) == 1 and asks(store, "e1") == []


def test_two_waiting_tasks_ask_two_holders_in_one_step(store):
    preempt.step(SLUG, store, ROWS, doc(), full("t3", "t4"), 1)
    actions = preempt.step(SLUG, store, ROWS, doc(), full("t3", "t4"), 2)
    assert len(actions) == 2
    assert [item.text.split()[6] for item in asks(store, "e2") + asks(store, "e1")] == ["t3", "t4"]


def test_a_task_that_stopped_waiting_starts_its_tick_over(store):
    preempt.step(SLUG, store, ROWS, doc(), full("t3"), 1)
    preempt.step(SLUG, store, ROWS, doc(), full(), 2)
    assert preempt.step(SLUG, store, ROWS, doc(), full("t3"), 3) == []
    assert store.redis.smembers(store.key(SLUG, preempt.WAITING)) == {"t3"}


def test_an_ask_passes_on_only_after_the_answer_window(store):
    preempt.step(SLUG, store, ROWS, doc(), full("t3"), 0)
    preempt.step(SLUG, store, ROWS, doc(), full("t3"), 1)
    assert preempt.step(SLUG, store, ROWS, doc(), full("t3"), preempt.ANSWER_MS) == []
    assert asks(store, "e1") == []
    preempt.step(SLUG, store, ROWS, doc(), full("t3"), 1 + preempt.ANSWER_MS)
    assert len(asks(store, "e1")) == 1 and len(asks(store, "e2")) == 1
    assert store.redis.hgetall(store.key(SLUG, preempt.ASKED)) == {
        "e2": '["t3", 1]',
        "e1": f'["t3", {1 + preempt.ANSWER_MS}]',
    }


@pytest.mark.feature("hub-preemption-suppresses-relaunch")
def test_a_departed_holder_is_forgotten_while_its_waiting_task_asks_nobody_else_in_the_window(
    store: RedisStore,
) -> None:
    preempt.step(SLUG, store, ROWS, doc(), full("t3"), 0)
    preempt.step(SLUG, store, ROWS, doc(), full("t3"), 1)
    assert preempt.step(SLUG, store, ROWS, doc(), full("t3", holders=[HOLDERS[0]]), 2) == []
    assert store.redis.hgetall(store.key(SLUG, preempt.ASKED)) == {}
    assert len(preempt.step(SLUG, store, ROWS, doc(), full("t3", holders=[HOLDERS[0]]), 1 + preempt.ANSWER_MS)) == 1
    assert store.redis.hgetall(store.key(SLUG, preempt.ASKED)) == {"e1": f'["t3", {1 + preempt.ANSWER_MS}]'}


@pytest.mark.feature("hub-preemption-suppresses-relaunch")
def test_an_admitted_attempt_keeps_the_episode_open_one_window_past_it(store: RedisStore) -> None:
    preempt.step(SLUG, store, ROWS, doc(), full("t3"), 0)
    preempt.step(SLUG, store, ROWS, doc(), full("t3"), 1)
    preempt.attempted(store, SLUG, "t3", 5)
    assert preempt.step(SLUG, store, ROWS, doc(), full("t3", holders=[HOLDERS[0]]), 4 + preempt.ANSWER_MS) == []
    assert len(preempt.step(SLUG, store, ROWS, doc(), full("t3", holders=[HOLDERS[0]]), 5 + preempt.ANSWER_MS)) == 1


@pytest.mark.feature("hub-preemption-suppresses-relaunch")
def test_an_attempt_opens_no_episode_and_each_write_expires_within_the_window(store: RedisStore) -> None:
    key = store.key(SLUG, preempt.EPISODE, "t3")
    preempt.attempted(store, SLUG, "t3", 1)
    assert store.redis.exists(key) == 0
    preempt.step(SLUG, store, ROWS, doc(), full("t3"), 1)
    preempt.step(SLUG, store, ROWS, doc(), full("t3"), 2)
    assert store.redis.get(key) == "2" and preempt.ANSWER_MS - 1_000 < store.redis.pttl(key) <= preempt.ANSWER_MS
    preempt.attempted(store, SLUG, "t3", 3)
    assert store.redis.get(key) == "3" and preempt.ANSWER_MS - 1_000 < store.redis.pttl(key) <= preempt.ANSWER_MS


@pytest.mark.feature("swarm-preempt-seat-reserve")
def test_step_remembers_the_lane_it_asked_for(store: RedisStore) -> None:
    preempt.step(SLUG, store, ROWS, doc(), full("t3"), 1)
    preempt.step(SLUG, store, ROWS, doc(), full("t3"), 2)
    assert store.redis.get(store.key(SLUG, preempt.LANE, "t3")) == "eng"


@pytest.mark.feature("swarm-preempt-seat-reserve")
def test_an_attempt_also_refreshes_the_reserved_lanes_ttl(store: RedisStore) -> None:
    key = store.key(SLUG, preempt.LANE, "t3")
    preempt.step(SLUG, store, ROWS, doc(), full("t3"), 1)
    preempt.step(SLUG, store, ROWS, doc(), full("t3"), 2)
    assert store.redis.get(key) == "eng" and preempt.ANSWER_MS - 1_000 < store.redis.pttl(key) <= preempt.ANSWER_MS
    preempt.attempted(store, SLUG, "t3", 3)
    assert store.redis.get(key) == "eng" and preempt.ANSWER_MS - 1_000 < store.redis.pttl(key) <= preempt.ANSWER_MS


@pytest.mark.feature("swarm-preempt-seat-reserve")
def test_an_attempt_refreshes_the_waiting_tasks_own_shrunk_lane_key(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("time.time", lambda: 100.0)
    key = store.key(SLUG, preempt.LANE, "t3")
    preempt.step(SLUG, store, ROWS, doc(), full("t3"), 1)
    preempt.step(SLUG, store, ROWS, doc(), full("t3"), 2)
    store.redis.pexpire(key, 100)
    preempt.attempted(store, SLUG, "t3", 3)
    assert store.redis.pttl(key) > 100


@pytest.mark.feature("swarm-preempt-seat-reserve")
def test_reserved_lanes_is_empty_before_any_ask(store: RedisStore) -> None:
    assert preempt.reserved_lanes(store, SLUG, 1) == frozenset()


@pytest.mark.feature("swarm-preempt-seat-reserve")
def test_reserved_lanes_returns_the_lane_of_a_pending_ask(store: RedisStore) -> None:
    preempt.step(SLUG, store, ROWS, doc(), full("t3"), 1)
    preempt.step(SLUG, store, ROWS, doc(), full("t3"), 2)
    assert preempt.reserved_lanes(store, SLUG, 2) == frozenset({"eng"})


@pytest.mark.feature("swarm-preempt-seat-reserve")
def test_reserved_lanes_forgets_an_expired_episode(store: RedisStore) -> None:
    preempt.step(SLUG, store, ROWS, doc(), full("t3"), 1)
    preempt.step(SLUG, store, ROWS, doc(), full("t3"), 2)
    assert preempt.reserved_lanes(store, SLUG, 2 + preempt.ANSWER_MS) == frozenset()


@pytest.mark.feature("swarm-preempt-seat-reserve")
def test_reserved_lanes_forgets_a_claimed_task(store: RedisStore) -> None:
    preempt.step(SLUG, store, ROWS, doc(), full("t3"), 1)
    preempt.step(SLUG, store, ROWS, doc(), full("t3"), 2)
    claimed = {**ROWS, "t3": {**ROWS["t3"], "state": "claimed"}}
    preempt.step(SLUG, store, claimed, doc(), full(), 3)
    assert preempt.reserved_lanes(store, SLUG, 3) == frozenset()


@pytest.mark.feature("swarm-preempt-seat-reserve")
def test_reserved_lanes_forgets_a_task_dropped_from_the_rows(store: RedisStore) -> None:
    preempt.step(SLUG, store, ROWS, doc(), full("t3"), 1)
    preempt.step(SLUG, store, ROWS, doc(), full("t3"), 2)
    dropped = {task_id: row for task_id, row in ROWS.items() if task_id != "t3"}
    preempt.step(SLUG, store, dropped, doc(), {}, 3)
    assert preempt.reserved_lanes(store, SLUG, 3) == frozenset()


@pytest.mark.feature("swarm-preempt-seat-reserve")
def test_reserved_lanes_holds_an_unclaimed_task_once_its_lane_has_room(store: RedisStore) -> None:
    preempt.step(SLUG, store, ROWS, doc(), full("t3"), 1)
    preempt.step(SLUG, store, ROWS, doc(), full("t3"), 2)
    preempt.step(SLUG, store, ROWS, doc(), {}, 3)
    assert preempt.reserved_lanes(store, SLUG, 3) == frozenset({"eng"})


@pytest.mark.feature("swarm-preempt-seat-reserve")
def test_reserved_lanes_takes_two_requests_however_many_tasks_wait(store: RedisStore) -> None:
    for task_id, lane, at in (("a", "eng", 5), ("b", "ci", 5), ("c", "plan", 5 - preempt.ANSWER_MS)):
        store.redis.sadd(store.key(SLUG, preempt.WAITING), task_id)
        store.redis.set(store.key(SLUG, preempt.EPISODE, task_id), at)
        store.redis.set(store.key(SLUG, preempt.LANE, task_id), lane)
    store.redis.sadd(store.key(SLUG, preempt.WAITING), "gone")
    asked: list[str] = []
    store.redis.server.on_command = lambda *command: asked.append(command[0])
    assert preempt.reserved_lanes(store, SLUG, 5) == frozenset({"eng", "ci"})
    assert asked == ["SMEMBERS", "MGET"]


@pytest.mark.feature("repeated-subject-notices-pass-the-seen-claim")
def test_each_ask_for_one_waiting_task_passes_the_seen_claim(store: RedisStore) -> None:
    """A holder reads a new ask after its lane refills and both the answer window and victim cooldown pass."""
    from scripts.inbox import seen

    inbox = InboxStore(store.redis)
    preempt.step(SLUG, store, ROWS, doc(), full("t3"), 1)
    preempt.step(SLUG, store, ROWS, doc(), full("t3"), 2)
    (first,) = seen.claim(inbox, "e2")
    preempt.step(SLUG, store, ROWS, doc(), {}, 3)
    preempt.step(SLUG, store, ROWS, doc(), full("t3"), 4)
    preempt.step(SLUG, store, ROWS, doc(), full("t3"), 2 + preempt.VICTIM_MS)
    assert [item.ref for item in seen.claim(inbox, "e2")] == [f"preempt:t3:{2 + preempt.VICTIM_MS}"]
    assert first.ref == "preempt:t3:2"


def refuse(store, task, seen_at, lane="eng"):
    from scripts.hive import placement_waits

    placement_waits.observe(store, SLUG, lane, task, "no eng hive has room: cpu", seen_at)


def test_an_urgent_task_that_placement_refuses_asks_nobody_to_hand_off(store):
    from scripts.hive import placement_waits

    refuse(store, "t3", 1)
    preempt.step(SLUG, store, ROWS, doc(), full("t3"), 1)
    assert preempt.step(SLUG, store, ROWS, doc(), full("t3"), 2) == []
    assert preempt.step(SLUG, store, ROWS, doc(), full("t3"), placement_waits.WAIT_MS) == []
    assert asks(store, "e1") == asks(store, "e2") == []
    assert store.redis.smembers(store.key(SLUG, preempt.WAITING)) == {"t3"}
    assert len(preempt.step(SLUG, store, ROWS, doc(), full("t3"), 1 + placement_waits.WAIT_MS)) == 1


def test_a_refused_urgent_task_does_not_hold_back_the_next_waiting_one(store):
    refuse(store, "t3", 1)
    preempt.step(SLUG, store, ROWS, doc(), full("t3", "t4"), 1)
    preempt.step(SLUG, store, ROWS, doc(), full("t3", "t4"), 2)
    assert [item.text.split()[6] for item in asks(store, "e2")] == ["t4"]


def test_a_placement_refusal_in_another_lane_still_asks_and_names_the_victim(store):
    refuse(store, "t3", 1, lane="ci")
    preempt.step(SLUG, store, ROWS, doc(), full("t3"), 1)
    assert len(preempt.step(SLUG, store, ROWS, doc(), full("t3"), 2)) == 1
    assert store.redis.hgetall(store.key(SLUG, preempt.VICTIMS)) == {"e2": "t3"}
    assert preempt.take_victim(store, SLUG, "e2")
    assert not preempt.take_victim(store, SLUG, "e2")


def test_an_urgent_task_whose_placement_stays_refused_asks_nobody_over_an_hour(store):
    probed = []

    def probe(lane, task):
        probed.append((lane, task["id"]))
        return "no eng hive has room: cpu"

    refuse(store, "t3", 1)
    for at in range(1, 60 * 60_000 + 2, 60_000):
        assert preempt.step(SLUG, store, ROWS, doc(), full("t3"), at, preempt.Placement(probe)) == []
    assert asks(store, "e1") == asks(store, "e2") == []
    assert set(probed) == {("eng", "t3")}
    assert len(preempt.step(SLUG, store, ROWS, doc(), full("t3"), 61 * 60_000)) == 1


def test_the_probe_returns_the_runtime_refusal_and_refuses_an_unresolved_profile():
    from types import SimpleNamespace

    from scripts.swarm.profile_choice import ProfileUnresolved

    def unresolved(lane, task):
        raise ProfileUnresolved(f"{lane} {task['id']} mixed")

    placed = SimpleNamespace(placement_refusal=lambda lane, task: f"{lane} {task['id']} refused")
    assert preempt.probe(placed, "eng", {"id": "t3"}) == "eng t3 refused"
    assert preempt.probe(SimpleNamespace(), "eng", {"id": "t3"}) == ""
    assert preempt.probe(SimpleNamespace(placement_refusal=unresolved), "eng", {"id": "t3"}) == (
        "profile unresolved: eng t3 mixed"
    )


def test_an_ask_is_recorded_before_its_message_so_a_failed_tick_never_resends_it(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    preempt.step(SLUG, store, ROWS, doc(), full("t3"), 1)

    class Down(InboxStore):
        def send(self, *args, **kwargs):
            raise ConnectionError("redis went away")

    monkeypatch.setattr(preempt.inbox_store, "InboxStore", Down)
    with pytest.raises(ConnectionError):
        preempt.step(SLUG, store, ROWS, doc(), full("t3"), 2)
    assert store.redis.hgetall(store.key(SLUG, preempt.ASKED)) == {"e2": '["t3", 2]'}
    monkeypatch.setattr(preempt.inbox_store, "InboxStore", InboxStore)
    assert preempt.step(SLUG, store, ROWS, doc(), full("t3"), 3) == []


@pytest.mark.feature("swarm-preempt-urgent-over-focused")
def test_focused_nonurgent_waiting_never_asks_urgent_focused_or_unknown_holders(store: RedisStore) -> None:
    rows = {**ROWS, "t3": {**ROWS["t3"], "rank": "normal"}, "t5": {"id": "t5", "phase": "p1", "state": "claimed"}}
    holders = [holder("e3", "t4"), holder("e4", "t5"), holder("e5", "gone")]
    focused = doc(
        {"verb": "focus", "target": "phases/p1"}, {"verb": "focus", "target": "tasks/t3"}, phases=[{"id": "p1"}]
    )
    ready = {"eng": ([rows["t3"]], holders)}
    preempt.step(SLUG, store, rows, focused, ready, 1)
    assert preempt.step(SLUG, store, rows, focused, ready, 2) == []


@pytest.mark.feature("swarm-preempt-urgent-over-focused")
@pytest.mark.parametrize("targets", [("tasks/t1", "tasks/t2"), ("phases/p1",), ("lane:eng",)])
def test_urgent_waiting_task_asks_a_focused_nonurgent_holder(store: RedisStore, targets: tuple[str, ...]) -> None:
    rows = {key: {**row, "phase": "p1", "lane": "eng"} for key, row in ROWS.items()}
    focused = doc(*({"verb": "focus", "target": target} for target in targets), phases=[{"id": "p1"}])
    ready = {"eng": ([rows["t3"]], HOLDERS)}
    assert preempt.step(SLUG, store, rows, focused, ready, 1) == []
    actions = preempt.step(SLUG, store, rows, focused, ready, 2)
    sent = asks(store, "e2")
    assert len(sent) == 1 and asks(store, "e1") == []
    assert [action.split(" decision=", 1)[0] for action in actions] == [
        f"asked e2 to hand off task t2 for urgent task t3 as message {sent[0].id}"
    ]
    assert preempt.step(SLUG, store, rows, focused, ready, 3) == []
    assert len(asks(store, "e2")) == 1


@pytest.mark.feature("swarm-preempt-urgent-over-focused")
@pytest.mark.parametrize("unfocused_fits", [True, False])
def test_urgent_waiting_prefers_a_fitting_unfocused_holder(store: RedisStore, unfocused_fits: bool) -> None:
    rows = {**ROWS, "t2": {**ROWS["t2"], "rank": "low"}}
    focused = doc({"verb": "focus", "target": "tasks/t2"})
    placement = preempt.Placement(eligible=lambda lane, task, agent: unfocused_fits or agent.name == "e2")
    preempt.step(SLUG, store, rows, focused, full("t3"), 1, placement)
    actions = preempt.step(SLUG, store, rows, focused, full("t3"), 2, placement)
    expected, other = ("e1", "e2") if unfocused_fits else ("e2", "e1")
    assert len(actions) == 1
    assert len(asks(store, expected)) == 1 and asks(store, other) == []


@pytest.mark.feature("swarm-preempt-urgent-over-focused")
@pytest.mark.parametrize("older_rank,expected", [("low", "e1"), ("normal", "e2")])
def test_focused_fallback_keeps_rank_and_newest_start_order(store: RedisStore, older_rank: str, expected: str) -> None:
    rows = {**ROWS, "t1": {**ROWS["t1"], "rank": older_rank}}
    focused = doc({"verb": "focus", "target": "tasks/t1"}, {"verb": "focus", "target": "tasks/t2"})
    holders = [holder("e1", "t1", started_at=1), holder("e2", "t2", started_at=9)]
    ready = full("t3", holders=holders)
    preempt.step(SLUG, store, rows, focused, ready, 1)
    assert len(preempt.step(SLUG, store, rows, focused, ready, 2)) == 1
    assert [name for name in ("e1", "e2") if asks(store, name)] == [expected]


@pytest.mark.feature("swarm-preempt-urgent-over-focused")
@pytest.mark.parametrize("guard,expected", [("recent", "e1"), ("ineligible", "e1"), ("probe", None)])
def test_focused_fallback_keeps_recent_victim_and_placement_guards(
    store: RedisStore, guard: str, expected: str | None
) -> None:
    focused = doc({"verb": "focus", "target": "tasks/t1"}, {"verb": "focus", "target": "tasks/t2"})
    if guard == "recent":
        store.redis.set(store.key(SLUG, preempt.RECENT, "t2"), 1, px=preempt.VICTIM_MS)
    placement = preempt.Placement(
        eligible=lambda lane, task, agent: guard != "ineligible" or agent.name == "e1",
        probe=lambda lane, task: "no place" if guard == "probe" else "",
    )
    preempt.step(SLUG, store, ROWS, focused, full("t3"), 1, placement)
    actions = preempt.step(SLUG, store, ROWS, focused, full("t3"), 2, placement)
    assert len(actions) == int(expected is not None)
    assert [name for name in ("e1", "e2") if asks(store, name)] == ([] if expected is None else [expected])


@pytest.mark.feature("swarm-preempt-urgent-over-focused")
@pytest.mark.parametrize("deferred", [False, True])
def test_urgent_waiting_protects_only_nondeferred_urgent_and_unknown_holders(store: RedisStore, deferred: bool) -> None:
    rows = {**ROWS, "t4": {**ROWS["t4"], "follow_up": deferred}}
    focused = {**doc({"verb": "focus", "target": "tasks/t4"}), "tasks": list(rows.values())}
    ready = full("t3", holders=[holder("e1", "t4"), holder("e2", "gone")])
    preempt.step(SLUG, store, rows, focused, ready, 1)
    assert len(preempt.step(SLUG, store, rows, focused, ready, 2)) == int(deferred)
    assert len(asks(store, "e1")) == int(deferred)
    assert asks(store, "e2") == []


def test_a_focused_normal_task_waits_like_an_urgent_one(store):
    rows = {**ROWS, "t6": {"id": "t6", "phase": "p1", "state": "open"}}
    focused = {**doc({"verb": "focus", "target": "phases/p1"}, phases=[{"id": "p1"}]), "tasks": list(rows.values())}
    ready = {"eng": ([rows["t6"]], HOLDERS)}
    preempt.step(SLUG, store, rows, focused, ready, 1)
    assert len(preempt.step(SLUG, store, rows, focused, ready, 2)) == 1
    assert preempt.step(SLUG, store, rows, doc(), {"eng": ([ROWS["t2"]], HOLDERS)}, 3) == []


def test_ties_in_rank_ask_the_holder_started_last(store):
    holders = [holder("e1", "t2", started_at=5), holder("e2", "t7", started_at=9), holder("e3", "t8", started_at=1)]
    rows = {**ROWS, "t7": {"id": "t7"}, "t8": {"id": "t8", "rank": "low"}}
    preempt.step(SLUG, store, rows, doc(), full("t3", holders=holders), 1)
    preempt.step(SLUG, store, rows, doc(), full("t3", holders=holders), 2)
    assert [name for name in ("e1", "e2", "e3") if asks(store, name)] == ["e3"]
    holders[2] = holder("e3", "t9", started_at=1)
    rows["t9"] = {"id": "t9"}
    store.redis.delete(store.key(SLUG, preempt.ASKED))
    preempt.step(SLUG, store, rows, doc(), full("t4", holders=holders), 3)
    preempt.step(SLUG, store, rows, doc(), full("t4", holders=holders), 4)
    assert [item.text.split()[6] for item in asks(store, "e2")] == ["t4"]


class Keyed:
    def __call__(self, task):
        return {"g": (-1, 0), "u": (0, 1), "n": (2, 2)}[task["id"]]


def test_a_successor_yields_just_behind_urgent_work_while_an_urgent_task_is_open(store):
    store.put_handoff(SLUG, "g", "pushed")
    tasks = [{"id": "g", "state": "open"}, {"id": "u", "rank": "urgent", "state": "open"}, {"id": "n", "state": "open"}]
    key = preempt.yielding(store, SLUG, {"tasks": tasks}, Keyed())
    assert [key(t) for t in tasks] == [(preempt.YIELDED, 0), (0, 1), (2, 2)]
    assert sorted(tasks, key=key) == [tasks[1], tasks[0], tasks[2]]


def test_yield_sort_reads_one_batch_and_refreshes_only_for_the_next_pass(store, monkeypatch):
    from unittest.mock import Mock

    tasks = [{"id": "g", "state": "open"}, {"id": "u", "rank": "urgent", "state": "open"}, {"id": "n", "state": "open"}]
    store.put_handoff(SLUG, "g", "pushed")
    batch = Mock(wraps=store.redis.mget)
    monkeypatch.setattr(store.redis, "mget", batch)
    key = preempt.yielding(store, SLUG, {"tasks": tasks}, Keyed())
    batch.assert_called_once_with([store.key(SLUG, "handoff", task["id"]) for task in tasks])
    monkeypatch.setattr(store, "handoff", Mock(side_effect=AssertionError("sort performed a Redis GET")))
    store.clear_handoff(SLUG, "g")
    for _ in range(3):
        assert sorted(tasks, key=key) == [tasks[1], tasks[0], tasks[2]]
    batch.assert_called_once()
    refreshed = preempt.yielding(store, SLUG, {"tasks": tasks}, Keyed())
    assert sorted(tasks, key=refreshed) == tasks
    assert batch.call_count == 2


def test_ordering_is_untouched_without_an_open_urgent_task_or_a_dispatcher_key(store, monkeypatch):
    from unittest.mock import Mock

    monkeypatch.setattr(store.redis, "mget", Mock(side_effect=AssertionError("unneeded Redis batch")))
    store.put_handoff(SLUG, "g", "pushed")
    keyed = Keyed()
    claimed = [{"id": "g", "state": "open"}, {"id": "u", "rank": "urgent", "state": "claimed"}]
    assert preempt.yielding(store, SLUG, {"tasks": claimed}, keyed) is keyed
    assert preempt.yielding(store, SLUG, {"tasks": [{"id": "u", "rank": "urgent", "state": "open"}]}, None) is None


def test_an_urgent_successor_and_a_fresh_guarded_task_keep_their_band(store):
    store.put_handoff(SLUG, "u", "pushed")
    tasks = [{"id": "g", "state": "open"}, {"id": "u", "rank": "urgent", "state": "open"}]
    key = preempt.yielding(store, SLUG, {"tasks": tasks}, Keyed())
    assert [key(t) for t in tasks] == [(-1, 0), (0, 1)]


def test_run_looks_only_at_lanes_whose_every_seat_is_held(store, monkeypatch):
    monkeypatch.setattr(preempt.dispatcher, "claim_key", lambda config, received, held: lambda task: (2, task["id"]))
    for name, task in (("e1", "t1"), ("e2", "t2"), ("x", "t9")):
        store.put_agent(SLUG, holder(name, task))
    calls = []

    def ready(slug, received, rows, received_doc, lane, dispatched):
        calls.append((slug, received is store, rows is ROWS, received_doc["tasks"], lane, dispatched({"id": "t1"})))
        return [ROWS["t3"]]

    probed = []
    seats = preempt.Seats(
        ROWS,
        lambda agent, rows: agent.name == "x",
        lambda agent, row: True,
        ready,
        preempt.Placement(lambda *a: probed.append(a) or ""),
    )
    config = store.config(SLUG)
    preempt.run(SLUG, config, store, doc(), 1, seats)
    actions = preempt.run(SLUG, config, store, doc(), 2, seats)
    assert calls == [(SLUG, True, True, doc()["tasks"], "eng", (2, "t1"))] * 2
    assert probed == [("eng", ROWS["t3"])]
    assert len(actions) == 1 and len(asks(store, "e2")) == 1
    store.update(SLUG, max_eng=0)
    assert preempt.run(SLUG, store.config(SLUG), store, doc(), 3, seats) == []
    assert len(calls) == 2


def test_a_seat_is_held_by_a_live_agent_that_still_owns_its_task():
    rows = {"t1": {"claimed_by": "e1"}, "t2": {"claimed_by": "someone"}}

    def ended(agent, received):
        return received is rows and agent.name == "x"

    seats = preempt.Seats(rows, ended, lambda agent, row: row.get("claimed_by", agent.name) == agent.name, None, None)
    agents = [holder("e1", "t1"), holder("x", "t1"), holder("e2", "t2"), holder("e3", "gone")]
    assert [seats.holds(a) for a in agents] == [True, False, False, True]


def test_a_lane_focus_covers_a_normal_task_in_that_lane(store):
    lane_task = {"id": "t6", "lane": "eng", "state": "open"}
    focused = {**doc({"verb": "focus", "target": "lane:eng"}), "tasks": [*ROWS.values(), lane_task]}
    graph = preempt.hierarchy.project(focused)[0]
    assert preempt.preferred(lane_task, focused, graph)
    assert not preempt.preferred({**lane_task, "lane": "ci"}, focused, graph)


@pytest.mark.feature("swarm-preempt-claim-view-once-per-pass")
def test_run_reads_every_full_lane_from_one_claim_view(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(preempt.dispatcher, "claim_key", lambda config, received, held: lambda task: (2, task["id"]))
    for name, task, lane in (("e1", "t1", "eng"), ("e2", "t2", "eng"), ("c1", "t9", "ci")):
        store.put_agent(SLUG, holder(name, task, lane=lane))
    built, read = [], []

    def view(slug: str, received: RedisStore, rows: dict, received_doc: dict, dispatched: Any) -> object:
        built.append((slug, received is store, rows is ROWS, dispatched({"id": "t1"})))
        return object()

    def ready(
        slug: str, received: RedisStore, rows: dict, received_doc: dict, lane: str, dispatched: Any, claims: object
    ) -> list:
        read.append((lane, claims))
        return []

    seats = preempt.Seats(ROWS, lambda *a: False, lambda *a: True, ready, preempt.Placement(), view)
    assert preempt.run(SLUG, store.config(SLUG), store, doc(), 1, seats) == []
    assert built == [(SLUG, True, True, (2, "t1"))]
    assert [lane for lane, _ in read] == ["eng", "ci"] and read[0][1] is read[1][1]


@pytest.mark.feature("hub-preemption-orders-for-full-lanes")
def test_a_pass_with_no_full_lane_orders_no_tasks(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    def unneeded(*args: object, **kwargs: object) -> None:
        raise AssertionError("a pass with no full lane ordered the tasks")

    monkeypatch.setattr(preempt.dispatcher, "claim_key", unneeded)
    monkeypatch.setattr(store, "handoff_tasks", unneeded)
    store.put_agent(SLUG, holder("e1", "t1"))
    seats = preempt.Seats(ROWS, lambda *a: False, lambda *a: True, unneeded, preempt.Placement(), unneeded)
    assert preempt.run(SLUG, store.config(SLUG), store, doc(), 1, seats) == []


@pytest.mark.feature("hub-preemption-orders-for-full-lanes")
def test_the_yield_order_asks_for_the_handoffs_of_open_tasks_only(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[list[str]] = []

    def handoffs(slug: str, tasks: list[str]) -> set[str]:
        asked.append(tasks)
        return {"g"}

    monkeypatch.setattr(store, "handoff_tasks", handoffs)
    tasks = [
        {"id": "g", "state": "open"},
        {"id": "u", "rank": "urgent", "state": "open"},
        {"id": "n", "state": "done"},
    ]
    key = preempt.yielding(store, SLUG, {"tasks": tasks}, Keyed())
    assert asked == [["g", "u"]]
    assert [key(task) for task in tasks] == [(preempt.YIELDED, 0), (0, 1), (2, 2)]


@pytest.mark.feature("swarm-preempt-decision-snapshot")
@pytest.mark.parametrize("waiting", [("t3",), ("t3", "t4")])
def test_run_captures_every_lane_before_send(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, waiting: tuple[str, ...]
) -> None:
    from scripts.swarm import capacity

    monkeypatch.setattr(preempt.dispatcher, "claim_key", lambda *args: None)
    caps = {"eng": 2, "ci": 2, "plan": 0, "review": 1}
    store.redis.set(store.key(SLUG, "quota-capacity"), json.dumps({"effective": caps, "autoscale": {}}))
    for name, task, lane in (
        ("e1", "t1", "eng"),
        ("e2", "t2", "eng"),
        ("c1", "t9", "ci"),
        ("p1", "t8", "plan"),
        ("dead", "t7", "review"),
        ("stale", "t6", "review"),
    ):
        store.put_agent(SLUG, holder(name, task, lane=lane))
    seats = preempt.Seats(
        ROWS,
        lambda agent, rows: agent.name == "dead",
        lambda agent, row: agent.name != "stale",
        lambda *args: [ROWS[task] for task in waiting],
        preempt.Placement(),
    )
    config = store.config(SLUG)
    assert preempt.run(SLUG, config, store, doc(), 1, seats) == []
    original = InboxStore.send

    def forbidden(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("Decision state was read after send")

    def send(inbox: InboxStore, *args: Any, **kwargs: Any) -> Any:
        store.redis.set(store.key(SLUG, "quota-capacity"), json.dumps({"effective": {"eng": 99}, "autoscale": {}}))
        store.put_agent(SLUG, holder("late", "t5"))
        monkeypatch.setattr(capacity, "read", forbidden)
        monkeypatch.setattr(store, "agents", forbidden)
        return original(inbox, *args, **kwargs)

    monkeypatch.setattr(InboxStore, "send", send)
    actions = preempt.run(SLUG, config, store, doc(), 2, seats)
    assert len(actions) == len(waiting)
    expected = {
        "eng": {"held": 2, "cap": 2},
        "ci": {"held": 1, "cap": 2},
        "plan": {"held": 1, "cap": 0},
        "review": {"held": 0, "cap": 1},
    }
    assert [json.loads(action.split(" decision=", 1)[1])["lanes"] for action in actions] == [expected] * len(waiting)


AUTO_DECISION = {
    "configured": {"eng": 2, "ci": 7, "plan": 1, "review": 0},
    "effective": {"eng": 2, "ci": 7, "plan": 1, "review": 0},
    "autoscale": {"ceilings": {"eng": 2, "ci": 7, "plan": 1}},
}


def lane_seats(waiting: dict[str, Any]) -> preempt.Seats:
    rows = {**ROWS, waiting["id"]: waiting}
    return preempt.Seats(rows, lambda *a: False, lambda *a: True, lambda *a: [waiting], preempt.Placement())


@pytest.mark.feature("swarm-caps-in-force")
def test_a_manual_swarm_below_its_configured_cap_asks_nobody_to_hand_off_over_an_old_automatic_decision(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(preempt.dispatcher, "claim_key", lambda *args: None)
    store.redis.set(store.key(SLUG, "quota-capacity"), json.dumps(AUTO_DECISION))
    config = store.update(SLUG, scaling="manual", max_eng=30, max_ci=30, max_plan=2)
    for row in HOLDERS:
        store.put_agent(SLUG, row)
    seats = lane_seats(ROWS["t3"])
    assert [preempt.run(SLUG, config, store, doc(), now, seats) for now in (1, 2)] == [[], []]
    assert asks(store, "e1") == asks(store, "e2") == []


@pytest.mark.feature("swarm-caps-in-force")
def test_a_manual_swarm_at_its_configured_cap_asks_a_holder_whatever_an_old_automatic_decision_allowed(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(preempt.dispatcher, "claim_key", lambda *args: None)
    roomy = {**AUTO_DECISION, "effective": {"eng": 9, "ci": 9, "plan": 9, "review": 9}}
    store.redis.set(store.key(SLUG, "quota-capacity"), json.dumps(roomy))
    config = store.update(SLUG, scaling="manual", max_eng=2, max_ci=30, max_plan=2)
    for row in HOLDERS:
        store.put_agent(SLUG, row)
    seats = lane_seats(ROWS["t3"])
    assert [len(preempt.run(SLUG, config, store, doc(), now, seats)) for now in (1, 2)] == [0, 1]
    assert len(asks(store, "e2")) == 1


@pytest.mark.feature("swarm-caps-in-force")
def test_a_manual_swarm_with_a_zero_plan_cap_preempts_on_the_one_plan_seat_its_open_plan_work_holds(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(preempt.dispatcher, "claim_key", lambda *args: None)
    store.redis.set(store.key(SLUG, "quota-capacity"), json.dumps({**AUTO_DECISION, "effective": {"eng": 2}}))
    config = store.update(SLUG, scaling="manual", max_plan=0)
    store.put_agent(SLUG, holder("p1", "t2", lane="plan"))
    waiting = {**ROWS["t3"], "lane": "plan"}
    found = {**doc(), "tasks": [ROWS["t1"], ROWS["t2"], waiting]}
    seats = lane_seats(waiting)
    assert [len(preempt.run(SLUG, config, store, found, now, seats)) for now in (1, 2)] == [0, 1]
    assert len(asks(store, "p1")) == 1


@pytest.mark.feature("swarm-preempt-decision-snapshot")
@pytest.mark.parametrize(
    "targets,holder_rank,waiting_rank,follow_up,focused",
    [
        ((), None, "urgent", False, False),
        (("tasks/t2",), "normal", "urgent", False, True),
        (("phases/p1",), "high", "urgent", False, True),
        (("lane:eng",), "low", "urgent", False, True),
        (("tasks/t2",), "urgent", "urgent", True, True),
        (("tasks/t3",), None, None, False, False),
    ],
)
def test_step_captures_selected_metadata_before_send(
    store: RedisStore,
    monkeypatch: pytest.MonkeyPatch,
    targets: tuple[str, ...],
    holder_rank: str | None,
    waiting_rank: str | None,
    follow_up: bool,
    focused: bool,
) -> None:
    rows = {key: {**row, "phase": "p1", "lane": "eng", "follow_up": False} for key, row in ROWS.items()}
    for task_id, rank in (("t2", holder_rank), ("t3", waiting_rank)):
        rows[task_id].pop("rank", None)
        if rank is not None:
            rows[task_id]["rank"] = rank
    rows["t2"]["follow_up"] = follow_up
    document = {
        "tasks": list(rows.values()),
        "phases": [{"id": "p1"}],
        "freezes": [{"verb": "focus", "target": target} for target in targets],
    }
    ready = {"eng": ([rows["t3"]], [holder("e2", "t2")])}
    assert preempt.step(SLUG, store, rows, document, ready, 1) == []
    original = InboxStore.send

    def send(inbox: InboxStore, *args: Any, **kwargs: Any) -> Any:
        rows["t2"]["rank"] = "critical"
        rows["t3"]["rank"] = "low"
        document["freezes"].clear()
        document["phases"].clear()
        return original(inbox, *args, **kwargs)

    monkeypatch.setattr(InboxStore, "send", send)
    actions = preempt.step(SLUG, store, rows, document, ready, 2)
    assert len(actions) == 1
    assert json.loads(actions[0].split(" decision=", 1)[1]) == {
        "lanes": {},
        "holder_focused": focused,
        "holder_rank": holder_rank,
        "waiting_rank": waiting_rank,
    }


@pytest.mark.feature("swarm-preempt-decision-snapshot")
def test_multiple_asks_keep_their_own_selected_metadata(store: RedisStore) -> None:
    ready = full("t3", "t4")
    assert preempt.step(SLUG, store, ROWS, doc(), ready, 1) == []
    actions = preempt.step(SLUG, store, ROWS, doc(), ready, 2)
    assert len(actions) == 2
    assert [json.loads(action.split(" decision=", 1)[1]) for action in actions] == [
        {"lanes": {}, "holder_focused": False, "holder_rank": None, "waiting_rank": "urgent"},
        {"lanes": {}, "holder_focused": False, "holder_rank": "high", "waiting_rank": "urgent"},
    ]


@pytest.mark.feature("swarm-preempt-decision-snapshot")
def test_a_stored_freeze_does_not_mark_the_selected_holder_focused(store: RedisStore) -> None:
    document = doc({"verb": "freeze", "target": "tasks/t2"})
    ready = full("t3")
    assert preempt.step(SLUG, store, ROWS, document, ready, 1) == []
    actions = preempt.step(SLUG, store, ROWS, document, ready, 2)
    sent = asks(store, "e2")
    assert len(sent) == 1 and asks(store, "e1") == []
    assert [action.split(" decision=", 1)[0] for action in actions] == [
        f"asked e2 to hand off task t2 for urgent task t3 as message {sent[0].id}"
    ]
    assert json.loads(actions[0].split(" decision=", 1)[1]) == {
        "lanes": {},
        "holder_focused": False,
        "holder_rank": None,
        "waiting_rank": "urgent",
    }


FIX = {"id": "fix", "lane": "ci", "rank": "urgent", "state": "open"}


@dataclass
class Crowd:
    """A swarm below every cap whose hives a and root are out of room for the urgent ci tasks it is given."""

    store: RedisStore
    tasks: list[dict[str, Any]]
    hives: frozenset[str] = frozenset({"a", "root"})
    probed: list[tuple[str, str]] = field(default_factory=lambda: list[tuple[str, str]]())
    ordered: list[str] = field(default_factory=lambda: list[str]())

    def seat(self, task: str, hive: str) -> None:
        name, number = self.store.next_name(SLUG, "eng", 1), len(self.store.agents(SLUG)) + 1
        seat = f"eng-{number}@{SLUG}"
        self.store.start_execution(SLUG, AgentRecord(name, "eng", task, harness="claude", hive=hive, seat=seat))

    def asked(self) -> dict[str, list[str]]:
        """The text of each ask, by the task of the agent it went to."""
        sent = {agent.task: asks(self.store, agent.name) for agent in self.store.agents(SLUG)}
        return {task: [item.text for item in items] for task, items in sent.items() if items}

    def at(self, *times: int) -> list[str]:
        rows = {**ROWS, "t5": {"id": "t5", "rank": "low", "state": "claimed"}, **{t["id"]: t for t in self.tasks}}

        def crowded(lane: str, task: dict[str, Any]) -> frozenset[str]:
            self.probed.append((lane, task["id"]))
            return self.hives

        def ready(slug: str, store: Any, rows: Any, doc: Any, lane: str, dispatched: Any) -> list[dict[str, Any]]:
            self.ordered.append(lane)
            return [task for task in self.tasks if task["lane"] == lane]

        seats = preempt.Seats(
            rows, lambda *a: False, lambda *a: True, ready, preempt.Placement(crowded=crowded), lambda *a: None
        )
        found = {**doc(), "tasks": list(rows.values())}
        return [
            action
            for now in times
            for action in preempt.run(SLUG, self.store.config(SLUG), self.store, found, now, seats)
        ]


@pytest.fixture
def crowd(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> Crowd:
    monkeypatch.setattr(preempt.dispatcher, "claim_key", lambda *args: None)
    store.update(SLUG, max_eng=9)
    found = Crowd(store, [FIX])
    for task, hive in (("t1", "a"), ("t2", "a"), ("t5", "b")):
        found.seat(task, hive)
    return found


@pytest.mark.feature("hub-preemption-hive-room")
def test_an_urgent_task_no_hive_has_room_for_asks_the_lowest_holder_on_a_crowded_hive(crowd: Crowd) -> None:
    assert crowd.at(1) == []
    (action,) = crowd.at(2)
    text = preempt.ROOM_TEXT.format(slug=SLUG, waiting="fix", lane="ci", task="t2")
    assert crowd.asked() == {"t2": [text]}
    assert "while no hive that takes ci work has room for one more agent, and your" in text
    lanes = json.loads(action.split(" decision=", 1)[1])["lanes"]
    assert lanes["ci"] == {"held": 0, "cap": 1} and lanes["eng"] == {"held": 3, "cap": 9}
    assert preempt.reservations(crowd.store, SLUG, 3) == {"fix": ("ci", 2)}
    assert crowd.at(3) == []


@pytest.mark.feature("hub-preemption-hive-room")
def test_a_holder_with_no_hive_on_record_sits_on_the_root_hive(crowd: Crowd) -> None:
    crowd.hives = frozenset({"root"})
    crowd.seat("t9", "")
    crowd.tasks.append({"id": "t9", "lane": "eng", "state": "claimed"})
    assert len(crowd.at(1, 2)) == 1
    assert list(crowd.asked()) == ["t9"]


@pytest.mark.feature("hub-preemption-hive-room")
@pytest.mark.parametrize("change", [{"rank": "high"}, {"state": "claimed"}, {"follow_up": True}])
def test_only_an_open_urgent_task_that_is_not_deferred_frees_hive_room(crowd: Crowd, change: dict[str, Any]) -> None:
    crowd.tasks = [{**FIX, **change}]
    assert crowd.at(1, 2, 3) == []
    assert crowd.probed == [] or "follow_up" in change


@pytest.mark.feature("hub-preemption-hive-room")
def test_a_lane_capped_at_zero_frees_no_hive_room(crowd: Crowd) -> None:
    crowd.store.update(SLUG, max_ci=0)
    assert crowd.at(1, 2) == []
    assert crowd.probed == crowd.ordered == []


@pytest.mark.feature("hub-preemption-hive-room")
def test_a_task_some_hive_has_room_for_orders_nothing_and_asks_nobody(crowd: Crowd) -> None:
    crowd.hives = frozenset()
    assert crowd.at(1, 2) == []
    assert crowd.probed == [("ci", "fix")] * 2 and crowd.ordered == []


@pytest.mark.feature("hub-preemption-hive-room")
def test_a_full_lane_and_a_crowded_task_ask_two_holders_in_one_pass(crowd: Crowd) -> None:
    crowd.store.update(SLUG, max_eng=3)
    crowd.tasks.append({"id": "t6", "lane": "eng", "rank": "urgent", "state": "open"})
    assert len(crowd.at(1, 2)) == 2
    assert sorted(crowd.asked()) == ["t2", "t5"]
    assert crowd.ordered == ["eng", "ci"] * 2 and set(crowd.probed) == {("ci", "fix")}


@pytest.mark.feature("hub-preemption-hive-room")
def test_crowded_tasks_of_two_lanes_each_ask_a_holder_in_one_pass(crowd: Crowd) -> None:
    crowd.tasks.append({**FIX, "id": "design", "lane": "plan"})
    assert len(crowd.at(1, 2)) == 2
    assert sorted(crowd.asked()) == ["t1", "t2"]


@pytest.mark.feature("hub-preemption-hive-room")
def test_a_deferred_task_ahead_of_a_crowded_one_does_not_stop_its_ask(crowd: Crowd) -> None:
    crowd.tasks = [{**FIX, "id": "later", "follow_up": True}, FIX]
    (action,) = crowd.at(1, 2)
    assert "for urgent task fix as message" in action


@pytest.mark.feature("hub-preemption-hive-room")
def test_a_recorded_wait_for_hive_room_does_not_hold_the_ask_back(crowd: Crowd) -> None:
    refuse(crowd.store, "fix", 1, lane="ci")
    assert len(crowd.at(1, 2)) == 1


@pytest.mark.feature("hub-preemption-hive-room")
def test_an_asked_holder_of_another_lane_is_not_asked_again(crowd: Crowd) -> None:
    crowd.at(1, 2, 3)
    assert len(crowd.at(2 + preempt.VICTIM_MS)) == 1
    assert {task: len(texts) for task, texts in crowd.asked().items()} == {"t1": 1, "t2": 1}


MINUTE_MS = 60_000
PUSHED_AT = 1_000


def pushed_by(*names: str) -> preempt.Placement:
    return preempt.Placement(pushed=lambda task, agent: PUSHED_AT if agent.name in names else None)


def asked(
    store: RedisStore,
    placement: preempt.Placement,
    at: int,
    rows: dict[str, Any] = ROWS,
    holders: list[AgentRecord] = HOLDERS,
    document: dict[str, Any] | None = None,
) -> list[str]:
    ready = {"eng": ([rows["t3"]], holders)}
    found = document or {**doc(), "tasks": list(rows.values())}
    preempt.step(SLUG, store, rows, found, ready, at - 1, placement)
    preempt.step(SLUG, store, rows, found, ready, at, placement)
    return [agent.name for agent in holders if asks(store, agent.name)]


@pytest.mark.feature("swarm-preempt-spares-pushed-work")
def test_a_holder_with_pushed_work_is_spared_for_45_minutes_even_as_the_only_lower_one(store: RedisStore) -> None:
    only = [HOLDERS[1]]
    last = PUSHED_AT + 45 * MINUTE_MS - 1
    assert asked(store, pushed_by("e2"), last, holders=only) == []
    assert asked(store, pushed_by("e2"), last + 1, holders=only) == ["e2"]


@pytest.mark.feature("swarm-preempt-spares-pushed-work")
def test_the_next_lower_holder_is_asked_in_place_of_the_one_with_pushed_work(store: RedisStore) -> None:
    assert asked(store, pushed_by("e2"), PUSHED_AT + 2) == ["e1"]


@pytest.mark.feature("swarm-preempt-spares-pushed-work")
def test_a_deferred_follow_up_with_pushed_work_is_spared(store: RedisStore) -> None:
    rows = {**ROWS, "t2": {**ROWS["t2"], "follow_up": True}}
    assert asked(store, pushed_by("e2"), PUSHED_AT + 2, rows) == ["e1"]


@pytest.mark.feature("swarm-preempt-spares-pushed-work")
def test_urgent_work_asks_a_focused_holder_when_every_unfocused_one_has_pushed_work(store: RedisStore) -> None:
    focused = doc({"verb": "focus", "target": "tasks/t1"})
    assert asked(store, pushed_by("e2"), PUSHED_AT + 2, document=focused) == ["e1"]
    assert asks(store, "e2") == []


@pytest.mark.feature("swarm-preempt-spares-pushed-work")
def test_a_focused_holder_with_pushed_work_is_spared(store: RedisStore) -> None:
    focused = doc({"verb": "focus", "target": "tasks/t1"}, {"verb": "focus", "target": "tasks/t2"})
    assert asked(store, pushed_by("e1", "e2"), PUSHED_AT + 2, document=focused) == []


@pytest.mark.feature("swarm-preempt-spares-pushed-work")
def test_an_outage_task_still_moves_a_holder_with_pushed_work(store: RedisStore) -> None:
    rows = {**ROWS, "t3": {**ROWS["t3"], "critical": True}}
    assert asked(store, pushed_by("e1", "e2"), PUSHED_AT + 2, rows) == ["e2"]


@pytest.mark.feature("swarm-preempt-spares-pushed-work")
@pytest.mark.parametrize(
    ("setting", "minutes"), [("10", 10), ("0", 0), ("", 45), ("soon", 45), ("-5", 45), ("2.5", 45), ("²", 45)]
)
def test_the_setting_moves_the_time_and_a_bad_value_keeps_the_default(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, setting: str, minutes: int
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_PREEMPT_PUSHED_MINUTES", setting)
    only = [HOLDERS[1]]
    if minutes:
        assert asked(store, pushed_by("e2"), PUSHED_AT + minutes * MINUTE_MS - 1, holders=only) == []
    assert asked(store, pushed_by("e2"), PUSHED_AT + minutes * MINUTE_MS + 1, holders=only) == ["e2"]


@pytest.mark.feature("swarm-preempt-spares-pushed-work")
def test_no_holder_is_asked_for_a_task_every_hive_refuses(store: RedisStore) -> None:
    refused = preempt.Placement(probe=lambda lane, task: "no live hive takes it")
    assert asked(store, refused, 2) == []
