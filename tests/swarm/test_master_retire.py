import json
from dataclasses import replace

import pytest

from scripts.inbox import exits
from scripts.inbox.store import CLOSED, Contended, InboxStore, Item
from scripts.swarm import launch_check, lifetime, live_binding, master_retire
from scripts.swarm.store import MASTER, SLAVE, AgentRecord, RedisStore, SwarmConfig
from scripts.swarm.tick import tick
from scripts.swarm_v2 import slave_seats
from tests.helpers.seat import seat_owner
from tests.swarm.test_tick import FakeLedger, FakeRuntime

WAIT = 5 * 60 * 1000
LAUNCH_CHECKED = True


@pytest.fixture
def swarm():
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    store.create(SwarmConfig("sw", "/repo", max_eng=0, max_ci=0))
    runtime, ledger = FakeRuntime(), FakeLedger([])
    tick("sw", store, ledger, runtime, 100)
    master = next(a for a in store.agents("sw") if a.lane == MASTER)
    master = replace(master, profile="master", model="opus", effort="high", account="team")
    store.put_agent("sw", master)
    launch_check.forget(store, "sw", master.name)
    return store, runtime, ledger, master


def mismatch(runtime, name, **wrong):
    runtime.bindings = lambda agents: {
        a.name: {**live_binding.assignment(a), "hooks": True, **(wrong if a.name == name else {})}
        for a in agents
        if a.name in runtime.live
    }


def is_ask(item: Item) -> bool:
    return item.ref.startswith(f"{master_retire.REF}:")


def asks(store: RedisStore, name: str) -> list[Item]:
    return [i for i in InboxStore(store.redis).inbox(store.seats.seat_of(name) or name) if is_ask(i)]


def current(store, name):
    return next(a for a in store.agents("sw") if a.name == name)


def test_a_mismatched_live_master_hands_off_before_it_is_retired(swarm):
    store, runtime, ledger, master = swarm
    inbox = InboxStore(store.redis)
    mismatch(runtime, master.name, model="sonnet")
    actions = tick("sw", store, ledger, runtime, 200)
    assert f"asked {master.name} for a handoff before retiring it: mismatched model" in actions
    assert master.name not in runtime.killed
    (ask,) = asks(store, master.name)
    assert ask.state == "pending" and "agentihooks swarm sw handoff" in ask.text and "5 minutes" in ask.text
    actions = tick("sw", store, ledger, runtime, 300)
    assert f"waiting on {master.name}'s handoff before retiring it: mismatched model" in actions
    assert master.name not in runtime.killed and len(asks(store, master.name)) == 1
    store.put_handoff("sw", MASTER, "caps stay at four")
    store.put_agent("sw", replace(current(store, master.name), state="finished"))
    exits.settle(inbox, master.name, master.seat, "handed off its seat")
    tick("sw", store, ledger, runtime, 400)
    assert runtime.killed == [master.name]
    successor, primed = runtime.masters[-1]
    assert successor != master.name
    assert primed["handoff"] == "caps stay at four"
    assert primed["launch_assignment"]["model"] == "opus"
    assert inbox.get(ask.id).state == "done"
    assert inbox.pending_items(master.seat) == [] and inbox.pending_items(successor) == []
    assert master_retire.reason(store, "sw", master.name) == ""


@pytest.mark.feature("master-retire-ask-reaches-the-master")
def test_a_master_with_a_live_slave_gets_the_retire_ask_at_its_own_seat(
    swarm: tuple[RedisStore, FakeRuntime, FakeLedger, AgentRecord],
) -> None:
    store, _, _, master = swarm
    seat = master.seat
    beside = slave_seats.slave_seat_address("sw", seat)
    slave = AgentRecord(store.next_name("sw", SLAVE), SLAVE, SLAVE, pane_id="w1:s1", seat=beside, harness="claude")
    store.put_agent("sw", replace(slave, state="working"))
    store.seats.occupy(beside, slave.name, 150)
    assert slave_seats.reroute_item(store.redis, exits.BY, seat) == beside
    said = master_retire.hold(store, "sw", replace(master, state="working"), "mismatched account", True, 200)
    assert said == f"asked {master.name} for a handoff before retiring it: mismatched account"
    inbox = InboxStore(store.redis)
    held = {address: [item.state for item in inbox.inbox(address) if is_ask(item)] for address in (seat, beside)}
    assert held == {seat: ["pending"], beside: []}


@pytest.mark.feature("master-retire-ask-reaches-the-master")
def test_the_live_check_plays_the_ask_beside_a_live_slave_and_fails_once_the_store_gives_the_seat_away(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.feature_checks import retire_ask_seat

    assert retire_ask_seat.main() == 0
    monkeypatch.setattr(
        master_retire, "InboxStore", lambda redis, **given: InboxStore(redis, **{**given, "keep_seat": False})
    )
    assert retire_ask_seat.main() == 1


@pytest.mark.parametrize("minutes", ["", "2"])
def test_a_master_without_a_handoff_is_retired_at_the_deadline(swarm, monkeypatch, minutes):
    store, runtime, ledger, master = swarm
    if minutes:
        monkeypatch.setenv(master_retire.MINUTES, minutes)
    wait = int(float(minutes or 5) * 60 * 1000)
    mismatch(runtime, master.name, effort="low")
    tick("sw", store, ledger, runtime, 200)
    (ask,) = asks(store, master.name)
    assert f"{minutes or 5} minutes" in ask.text
    tick("sw", store, ledger, runtime, 200 + wait - 1)
    assert master.name not in runtime.killed
    actions = tick("sw", store, ledger, runtime, 200 + wait)
    assert any(a.startswith(f"retired {master.name} after mismatched effort") for a in actions)
    assert runtime.killed == [master.name]
    assert InboxStore(store.redis).get(ask.id).state == "done"
    assert master_retire.reason(store, "sw", master.name) == ""
    assert runtime.masters[-1][0] != master.name


def test_a_master_whose_process_is_gone_is_retired_without_asking(swarm):
    store, runtime, ledger, master = swarm
    runtime.bindings = lambda agents: {a.name: {"process": False} for a in agents}
    tick("sw", store, ledger, runtime, 200)
    assert master.name in runtime.killed
    assert asks(store, master.name) == []


def test_a_master_record_with_an_empty_field_is_flagged_and_never_retired(swarm):
    store, runtime, ledger, master = swarm
    store.put_agent("sw", replace(master, account=""))
    mismatch(runtime, master.name, account="team")
    for at in (200, 200 + WAIT, 200 + 2 * WAIT):
        tick("sw", store, ledger, runtime, at)
    assert master.name not in runtime.killed
    assert asks(store, master.name) == []
    report = json.loads(store.redis.hget(store.key("sw", "live-bindings"), master.name))
    assert (report["state"], report["differences"], report["unknown"]) == ("matching", {}, ["account"])
    assert [f.id for f in live_binding.findings(store, "sw")] == [f"live-binding/{master.name}/account"]


def test_a_stopping_swarm_asks_its_master_for_a_handoff_before_retiring_it(swarm):
    store, runtime, ledger, master = swarm
    store.update("sw", state="stopping")
    actions = tick("sw", store, ledger, runtime, 200)
    assert f"asked {master.name} for a handoff before retiring it: the swarm is stopping" in actions
    assert master.name not in runtime.killed
    store.put_handoff("sw", MASTER, "resume the review")
    store.put_agent("sw", replace(current(store, master.name), state="finished"))
    actions = tick("sw", store, ledger, runtime, 300)
    assert runtime.killed == [master.name] and actions[-1] == "stopped"
    assert store.handoff("sw", MASTER) == "resume the review"


def test_a_master_that_never_reported_is_retired_without_asking(swarm):
    store, runtime, ledger, master = swarm
    agent = replace(master, state="starting")
    assert master_retire.hold(store, "sw", agent, "test", True, 200) == ""
    assert asks(store, master.name) == []


def test_a_worker_is_never_held(swarm):
    store, _, _, master = swarm
    worker = replace(master, name="engineer@zz", lane="eng", task="t1")
    assert master_retire.hold(store, "sw", worker, "test", True, 200) == ""
    assert asks(store, worker.name) == []


def test_a_launch_check_failure_asks_a_reported_master_for_a_handoff_first(swarm, monkeypatch):
    from hooks.context import profile_chain

    monkeypatch.setattr(profile_chain, "read_state", lambda: {})
    store, runtime, ledger, master = swarm
    launch_check.begin(store, "sw", master, 100)
    actions = tick("sw", store, ledger, runtime, 100 + launch_check.DEADLINE_MS)
    asked = f"asked {master.name} for a handoff before retiring it: its launch check failed on joined"
    assert any(a.startswith(asked) for a in actions), actions
    assert master.name not in runtime.killed and len(runtime.masters) == 1
    actions = tick("sw", store, ledger, runtime, 100 + launch_check.DEADLINE_MS + WAIT)
    assert any(a.startswith(f"retired {master.name} after its launch check failed") for a in actions)
    assert runtime.killed == [master.name]


def test_a_failed_launch_retires_a_master_whose_ask_item_is_gone(swarm, monkeypatch):
    from hooks.context import profile_chain

    monkeypatch.setattr(profile_chain, "read_state", lambda: {})
    store, runtime, ledger, master = swarm
    launch_check.begin(store, "sw", master, 100)
    tick("sw", store, ledger, runtime, 100 + launch_check.DEADLINE_MS)
    key = store.key("sw", "master-retire-requests")
    record = json.loads(store.redis.hget(key, master.name))
    store.redis.hset(key, master.name, json.dumps({**record, "item": "gone"}))
    actions = tick("sw", store, ledger, runtime, 100 + launch_check.DEADLINE_MS + WAIT)
    assert any(a.startswith(f"retired {master.name} after its launch check failed") for a in actions), actions
    assert runtime.killed == [master.name]
    assert master_retire.reason(store, "sw", master.name) == ""


def test_forget_counts_a_missing_ask_item_as_already_forgotten(swarm):
    store, _, _, master = swarm
    record = {"at": 200, "reason": "test", "item": "gone"}
    store.redis.hset(store.key("sw", "master-retire-requests"), master.name, json.dumps(record))
    assert master_retire.forget(store, "sw", master.name) is True
    assert master_retire.reason(store, "sw", master.name) == ""
    assert master_retire.forget(store, "sw", master.name) is False


def test_a_contended_close_still_clears_the_request(swarm, monkeypatch):
    store, _, _, master = swarm
    master_retire.hold(store, "sw", master, "test", True, 200)

    def contended(*_):
        raise Contended("changed meanwhile")

    monkeypatch.setattr(InboxStore, "close", contended)
    assert master_retire.forget(store, "sw", master.name) is True
    assert master_retire.reason(store, "sw", master.name) == ""
    assert master_retire.forget(store, "sw", master.name) is False


def test_a_lost_close_race_is_retried_until_the_ask_is_closed(swarm, monkeypatch):
    store, _, _, master = swarm
    master_retire.hold(store, "sw", master, "test", True, 200)
    (ask,) = asks(store, master.name)
    close, lost = InboxStore.close, []

    def racing(inbox, *args):
        if len(lost) < 2:
            lost.append(args)
            raise Contended("changed meanwhile")
        return close(inbox, *args)

    monkeypatch.setattr(InboxStore, "close", racing)
    assert master_retire.forget(store, "sw", master.name) is True
    assert len(lost) == 2
    assert InboxStore(store.redis).get(ask.id).state == "done"
    assert master_retire.reason(store, "sw", master.name) == ""


def test_a_close_that_keeps_losing_gives_up_after_its_attempts(swarm, monkeypatch):
    store, _, _, master = swarm
    master_retire.hold(store, "sw", master, "test", True, 200)
    (ask,) = asks(store, master.name)
    calls = []

    def contended(*args):
        calls.append(args)
        raise Contended("changed meanwhile")

    monkeypatch.setattr(InboxStore, "close", contended)
    assert master_retire.forget(store, "sw", master.name) is True
    assert len(calls) == master_retire.CLOSE_ATTEMPTS == 3
    assert InboxStore(store.redis).get(ask.id).state == "pending"


def test_an_idle_master_that_hands_off_is_retired_and_not_respawned(swarm):
    store, runtime, ledger, master = swarm
    hours = 6 * 60 * 60 * 1000
    runtime.statuses[master.name] = "idle"
    actions = tick("sw", store, ledger, runtime, hours + 200)
    assert f"asked {master.name} for a handoff before retiring it: the swarm idle limit" in actions
    runtime.statuses[master.name] = "working"
    tick("sw", store, ledger, runtime, hours + 300)
    assert master.name not in runtime.killed
    assert master_retire.reason(store, "sw", master.name) == "the swarm idle limit"
    store.put_handoff("sw", MASTER, "nothing left to do")
    store.put_agent("sw", replace(current(store, master.name), state="finished"))
    exits.settle(InboxStore(store.redis), master.name, master.seat, "handed off its seat")
    tick("sw", store, ledger, runtime, hours + 400)
    assert runtime.killed == [master.name]
    assert len(runtime.masters) == 1 and store.agents("sw") == []
    assert store.handoff("sw", MASTER) == "nothing left to do"


def test_an_idle_master_without_a_handoff_retires_at_the_deadline(swarm):
    store, runtime, ledger, master = swarm
    hours = 6 * 60 * 60 * 1000
    runtime.statuses[master.name] = "idle"
    tick("sw", store, ledger, runtime, hours + 200)
    tick("sw", store, ledger, runtime, hours + 200 + WAIT - 1)
    assert master.name not in runtime.killed
    actions = tick("sw", store, ledger, runtime, hours + 200 + WAIT)
    assert f"retired {master.name} after the swarm idle limit" in actions
    assert len(runtime.masters) == 1 and store.agents("sw") == []


def test_a_zero_wait_retires_without_asking(swarm, monkeypatch):
    store, _, _, master = swarm
    monkeypatch.setenv(master_retire.MINUTES, "0")
    assert master_retire.hold(store, "sw", master, "test", True, 200) == ""
    assert asks(store, master.name) == []


def test_a_worker_record_with_an_empty_field_is_flagged_and_never_retired():
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    store.create(SwarmConfig("sw", "/repo", max_eng=1, max_ci=0))
    runtime, ledger = FakeRuntime(), FakeLedger([{"id": "one", "lane": "eng"}])
    seat_owner(store, ledger, runtime, "one", 100)
    tick("sw", store, ledger, runtime, 100)
    worker = next(a for a in store.agents("sw") if a.lane == "eng")
    store.put_agent("sw", replace(worker, profile="engineer", account=""))
    launch_check.forget(store, "sw", worker.name)
    mismatch(runtime, worker.name, account="team")
    tick("sw", store, ledger, runtime, 200)
    assert worker.name not in runtime.killed
    report = json.loads(store.redis.hget(store.key("sw", "live-bindings"), worker.name))
    assert (report["differences"], report["unknown"]) == ({}, ["account"])


def test_unknown_names_each_empty_field_the_live_process_holds():
    from scripts.swarm.store import AgentRecord

    live = {"harness": "claude", "home": "/h", "profile": "master", "model": "opus", "effort": "high", "account": "t"}
    bare = AgentRecord("master@zz", MASTER, MASTER)
    assert live_binding.unknown(bare, live) == ["harness", "profile", "model", "effort", "account"]
    assert live_binding.unknown(bare, {**live, "account": "", "model": ""}) == ["harness", "profile", "effort"]
    held = replace(bare, harness="claude", profile="master", model="opus", effort="high", account="team")
    assert live_binding.unknown(held, live) == []
    validated = replace(bare, profile_decision={"validation": {"home": "/h", "model": "opus", "effort": "high"}})
    assert live_binding.unknown(validated, live) == ["harness", "profile", "account"]
    assert live_binding.unknown(replace(held, harness=""), live) == ["harness"]
    assert live_binding.unknown(replace(held, profile=""), live) == ["profile"]
    assert live_binding.compare(replace(held, profile=""), {**live, "account": "team", "hooks": True}) == {}
    assert live_binding.compare(bare, {**live, "hooks": True}) == {}
    moved = {**live, "home": "/elsewhere", "hooks": True}
    assert list(live_binding.compare(validated, moved)) == ["home"]
    assert live_binding.compare(bare, {**live, "hooks": False}) == {"hooks": {"expected": True, "actual": False}}


def test_only_a_compared_report_carries_unknown_fields(swarm):
    store, _, _, master = swarm
    bare = replace(master, account="")
    live_binding.record(store, "sw", bare, {"pane": "open"}, 1)
    assert "unknown" not in json.loads(store.redis.hget(store.key("sw", "live-bindings"), master.name))
    live_binding.record(store, "sw", bare, {"process": False}, 2)
    assert "unknown" not in json.loads(store.redis.hget(store.key("sw", "live-bindings"), master.name))
    facts = {**live_binding.assignment(master), "hooks": True}
    live_binding.record(store, "sw", bare, facts, 3)
    assert json.loads(store.redis.hget(store.key("sw", "live-bindings"), master.name))["unknown"] == ["account"]
    (finding,) = live_binding.findings(store, "sw")
    assert finding.summary == f"{master.name} has no recorded account"
    assert finding.evidence == ("the record never held account, so it is not compared and never retires the agent",)
    assert (finding.threshold, finding.measure) == ("assigned launch must be recorded", 1)


def test_a_request_is_kept_under_its_own_key_with_its_time_reason_and_item(swarm):
    store, _, _, master = swarm
    assert master_retire.hold(store, "sw", master, "a test", True, 200).startswith("asked")
    record = json.loads(store.redis.hget(store.key("sw", "master-retire-requests"), master.name))
    (ask,) = asks(store, master.name)
    assert record == {"at": 200, "reason": "a test", "item": ask.id, "world": ""}
    assert ask.sender == "swarm"
    assert master_retire.reason(store, "sw", master.name) == "a test"


def test_a_finished_master_is_never_asked(swarm):
    store, _, _, master = swarm
    assert master_retire.hold(store, "sw", replace(master, state="finished"), "test", True, 200) == ""
    assert asks(store, master.name) == []


def test_a_fractional_wait_still_asks_and_holds(swarm, monkeypatch):
    store, _, _, master = swarm
    monkeypatch.setenv(master_retire.MINUTES, "0.5")
    assert master_retire.hold(store, "sw", master, "test", True, 200).startswith("asked")
    assert "0.5 minutes" in asks(store, master.name)[0].text
    assert master_retire.hold(store, "sw", master, "test", True, 200 + 29_999).startswith("waiting")
    assert master_retire.hold(store, "sw", master, "test", True, 200 + 30_000) == ""


def test_forget_closes_an_open_request_once_and_reports_whether_one_existed(swarm):
    store, _, _, master = swarm
    inbox = InboxStore(store.redis)
    assert master_retire.forget(store, "sw", master.name) is False
    master_retire.hold(store, "sw", master, "test", True, 200)
    (ask,) = asks(store, master.name)
    inbox.close(ask.id, master.name, "done", "handed off")
    assert master_retire.forget(store, "sw", master.name) is True
    assert inbox.get(ask.id).state == "done"
    assert master_retire.reason(store, "sw", master.name) == ""
    master_retire.hold(store, "sw", master, "again", True, 300)
    second = next(i for i in asks(store, master.name) if i.id != ask.id)
    master_retire.forget(store, "sw", master.name)
    assert inbox.get(second.id).state == "done"


@pytest.mark.feature("inbox-notices-pass-the-seen-claim")
def test_each_retire_ask_passes_the_seen_claim(swarm: tuple[RedisStore, FakeRuntime, FakeLedger, AgentRecord]) -> None:
    from scripts.inbox import seen

    store, _, _, master = swarm
    inbox = InboxStore(store.redis)
    assert master_retire.hold(store, "sw", master, "a test", True, 200).startswith("asked")
    (first,) = [item for item in seen.claim(inbox, master.name) if "retiring you: a test." in item.text]
    assert master_retire.forget(store, "sw", master.name) is True
    assert master_retire.hold(store, "sw", master, "another test", True, 300).startswith("asked")
    (second,) = [item for item in seen.claim(inbox, master.name) if "retiring you: another test." in item.text]
    assert second.id != first.id
    assert inbox.get(first.id).state == "done"
    assert inbox.get(second.id).state not in CLOSED


def test_a_master_on_a_joined_hive_is_retired_and_its_ask_closed_in_the_hive_inbox(
    swarm: tuple[RedisStore, FakeRuntime, FakeLedger, AgentRecord], monkeypatch: pytest.MonkeyPatch
) -> None:
    store, _, _, master = swarm
    monkeypatch.setattr(
        InboxStore, "home", lambda self, address: "hive-a" if address in {master.name, master.seat} else ""
    )
    assert master_retire.hold(store, "sw", master, "test", True, 200).startswith("asked")
    hive = InboxStore(store.redis, world="hive-a")
    (ask,) = [i for i in hive.inbox(master.seat) if is_ask(i)]
    assert asks(store, master.name) == []
    assert master_retire.hold(store, "sw", master, "test", True, 200 + WAIT) == ""
    assert hive.get(ask.id).state == "done"
    assert master_retire.reason(store, "sw", master.name) == ""


def test_a_hold_made_from_a_hive_member_closes_its_ask_in_that_member_world(
    swarm: tuple[RedisStore, FakeRuntime, FakeLedger, AgentRecord], monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.hive import scope

    store, _, _, master = swarm
    monkeypatch.setattr(scope, "member", lambda: "hive-b")
    assert master_retire.hold(store, "sw", master, "test", True, 200).startswith("asked")
    member = InboxStore(store.redis, world="hive-b")
    (ask,) = [i for i in member.inbox(master.seat) if is_ask(i)]
    monkeypatch.setattr(scope, "member", lambda: "")
    assert master_retire.hold(store, "sw", master, "test", True, 200 + WAIT) == ""
    assert member.get(ask.id).state == "done"


def test_the_idle_limit_leaves_a_master_held_for_another_reason_alone(swarm):
    store, runtime, ledger, master = swarm
    hours = 6 * 60 * 60 * 1000
    runtime.statuses[master.name] = "idle"
    mismatch(runtime, master.name, model="sonnet")
    tick("sw", store, ledger, runtime, hours + 200)
    assert master_retire.reason(store, "sw", master.name) == "mismatched model"
    assert store.redis.get(store.key("sw", "master-retired-tasks")) is None
    actions = tick("sw", store, ledger, runtime, hours + 200 + WAIT)
    assert any(a.startswith(f"retired {master.name} after mismatched model") for a in actions)
    assert store.redis.get(store.key("sw", "master-retired-tasks")) is None
    assert runtime.masters[-1][0] != master.name
    assert lifetime.IDLE_LIMIT == "the swarm idle limit"


def test_the_ask_names_its_reason_and_its_close_says_where_the_work_went(swarm):
    store, _, _, master = swarm
    master_retire.hold(store, "sw", master, "a named reason", True, 200)
    (ask,) = asks(store, master.name)
    assert ask.text.startswith("The swarm is retiring you: a named reason. ")
    master_retire.forget(store, "sw", master.name)
    assert InboxStore(store.redis).get(ask.id).reason == "done: the master handed off or was retired"


def test_a_master_at_exactly_the_idle_limit_is_not_asked(swarm):
    store, runtime, ledger, master = swarm
    runtime.statuses[master.name] = "idle"
    tick("sw", store, ledger, runtime, master.started_at + 6 * 60 * 60 * 1000)
    assert asks(store, master.name) == []


def test_a_done_master_past_the_idle_limit_is_asked(swarm):
    store, runtime, ledger, master = swarm
    runtime.statuses[master.name] = "done"
    tick("sw", store, ledger, runtime, master.started_at + 6 * 60 * 60 * 1000 + 1)
    assert master_retire.reason(store, "sw", master.name) == lifetime.IDLE_LIMIT


def test_a_held_master_does_not_stop_a_later_agent_from_being_verified(swarm):
    store, runtime, ledger, master = swarm
    worker = replace(master, name="worker@zz", lane="eng", task="t1", seat="eng-1@sw", pane_id="w1:p9")
    store.put_agent("sw", worker)
    assert [a.name for a in store.agents("sw")] == [master.name, worker.name]
    runtime.live.add(worker.name)
    runtime.bindings = lambda agents: {a.name: {**live_binding.assignment(a), "hooks": False} for a in agents}
    tick("sw", store, ledger, runtime, 200)
    assert master.name not in runtime.killed and worker.name in runtime.killed


def test_a_stopping_master_without_a_handoff_is_retired_at_the_deadline(swarm):
    store, runtime, ledger, master = swarm
    store.update("sw", state="stopping")
    tick("sw", store, ledger, runtime, 200)
    tick("sw", store, ledger, runtime, 200 + WAIT - 1)
    assert master.name not in runtime.killed
    actions = tick("sw", store, ledger, runtime, 200 + WAIT)
    assert runtime.killed == [master.name] and actions[-1] == "stopped"
