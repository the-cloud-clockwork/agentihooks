from dataclasses import replace

import pytest

from scripts.swarm.store import MASTER, AgentRecord, RedisStore, SwarmConfig
from scripts.swarm.tick import MASTER_DOWN, STARTUP_GRACE_MS, Placed, SpawnError, tick
from scripts.swarm_v2 import master_fill, master_seat_alarm
from scripts.swarm_v2.masters import MasterSeats
from tests.swarm.test_tick import FakeRuntime, masters, tasks


@pytest.fixture
def store():
    from tests.store_double import StoreDouble

    s = RedisStore(StoreDouble())
    s.create(SwarmConfig("sw", "/repo", max_eng=2, max_ci=1))
    return s


def test_a_raised_master_count_launches_a_master_in_every_seat(store):
    MasterSeats(store.redis).set_count("sw", 3)
    ledger, runtime = tasks(("t1", "eng")), FakeRuntime()
    tick("sw", store, ledger, runtime, 1)
    tick("sw", store, ledger, runtime, 2)
    assert sorted(a.seat for a in masters(store)) == ["master-2@sw", "master-3@sw", "master@sw"]
    assert len(runtime.masters) == 3


def test_a_master_that_ended_in_seat_two_is_respawned_in_seat_two(store):
    MasterSeats(store.redis).set_count("sw", 2)
    ledger, runtime = tasks(("t1", "eng")), FakeRuntime()
    tick("sw", store, ledger, runtime, 1)
    (second,) = [a for a in masters(store) if a.seat == "master-2@sw"]
    store.put_agent("sw", replace(second, state="finished"))
    runtime.live.discard(second.name)
    tick("sw", store, ledger, runtime, 2 + STARTUP_GRACE_MS)
    live = [a for a in masters(store) if a.state != "finished"]
    assert sorted(a.seat for a in live) == ["master-2@sw", "master@sw"]
    assert len(runtime.masters) == 3


def test_a_retired_lead_whose_record_drop_was_refused_does_not_hold_its_successor(store: RedisStore) -> None:
    from unittest.mock import patch

    from scripts.swarm.store import SwarmError
    from scripts.swarm.tick import _master, _retire_ended

    ledger, runtime = tasks(("t1", "eng")), FakeRuntime()
    tick("sw", store, ledger, runtime, 1)
    (lead,) = masters(store)
    runtime.live.discard(lead.name)
    refused = SwarmError("agent registry kept changing; retirement was not committed")
    with patch.object(store, "drop_agent", side_effect=refused), pytest.raises(SwarmError):
        _retire_ended("sw", store, ledger, runtime, ledger.rows, lead, 2)
    assert [a.name for a in masters(store)] == [lead.name]
    actions = _master("sw", store.config("sw"), store, runtime, 2 + STARTUP_GRACE_MS)
    assert len(runtime.masters) == 2
    successor = runtime.masters[1][0]
    assert f"spawned master {successor}" in actions
    assert [a.name for a in masters(store)] == [lead.name, successor]
    _retire_ended("sw", store, ledger, runtime, ledger.rows, lead, 3 + STARTUP_GRACE_MS)
    assert [a.name for a in masters(store)] == [successor]


def test_a_seat_two_master_that_crashed_without_finishing_is_dropped_and_refilled(store):
    from unittest.mock import patch

    from scripts.swarm import launch_check

    MasterSeats(store.redis).set_count("sw", 2)
    ledger, runtime = tasks(("t1", "eng")), FakeRuntime()
    with patch.object(launch_check, "begin") as begun:
        tick("sw", store, ledger, runtime, 1)
    (second,) = [a for a in masters(store) if a.seat == "master-2@sw"]
    assert second.state == "working"
    seat_checks = [c.args for c in begun.call_args_list if c.args[2].seat == second.seat]
    assert [(s is store, slug, record.name, at) for s, slug, record, at in seat_checks] == [
        (True, "sw", second.name, 1)
    ]
    runtime.live.discard(second.name)
    tick("sw", store, ledger, runtime, 2 + STARTUP_GRACE_MS)
    (refilled,) = [a for a in masters(store) if a.seat == "master-2@sw"]
    assert refilled.name != second.name and refilled.name in runtime.live


def test_a_live_seat_two_master_neither_blocks_nor_stands_in_for_an_ended_lead(store):
    MasterSeats(store.redis).set_count("sw", 2)
    ledger, runtime = tasks(("t1", "eng")), FakeRuntime()
    tick("sw", store, ledger, runtime, 1)
    (lead,) = [a for a in masters(store) if a.seat == "master@sw"]
    (second,) = [a for a in masters(store) if a.seat == "master-2@sw"]
    store.put_agent("sw", replace(lead, state="finished"))
    runtime.live.discard(lead.name)
    tick("sw", store, ledger, runtime, 2 + STARTUP_GRACE_MS)
    live = {a.seat: a.name for a in masters(store) if a.state != "finished"}
    assert live["master-2@sw"] == second.name
    assert live["master@sw"] not in {lead.name, second.name}
    assert len(runtime.masters) == 3


def test_a_seat_two_master_is_told_its_seat_count_and_owned_phases(store):
    MasterSeats(store.redis).set_count("sw", 2)
    runtime = FakeRuntime()
    tick("sw", store, tasks(("t1", "eng")), runtime, 1)
    (lead_task,) = [task for _, task in runtime.masters if task["id"] == MASTER]
    (seat_task,) = [task for _, task in runtime.masters if task["id"] == "master-2"]
    assert (seat_task["seat"], seat_task["masters"], seat_task["handoff"]) == ("master-2@sw", 2, "")
    assert isinstance(seat_task["owns"], list)
    assert "masters" not in lead_task


def test_a_seat_two_master_starts_from_its_seat_handoff_and_the_handoff_is_cleared(store):
    MasterSeats(store.redis).set_count("sw", 2)
    store.put_handoff("sw", "master-2", "seat two handoff")
    store.redis.hset(store.key("sw", "launch-assignments"), "master-2", '{"profile": "master"}')
    runtime = FakeRuntime()
    actions = tick("sw", store, tasks(("t1", "eng")), runtime, 1)
    (seat_task,) = [task for _, task in runtime.masters if task["id"] == "master-2"]
    assert (seat_task["handoff"], seat_task["launch_assignment"]) == ("seat two handoff", {"profile": "master"})
    assert store.handoff("sw", "master-2") == ""
    assert not store.redis.hexists(store.key("sw", "launch-assignments"), "master-2")
    assert "spawned master master@a1b2c3-0002 in seat master-2@sw" in actions


def test_no_seat_two_master_starts_without_a_session_slot(store):
    MasterSeats(store.redis).set_count("sw", 2)
    runtime = FakeRuntime(full=True)
    actions = tick("sw", store, tasks(("t1", "eng")), runtime, 1)
    assert not [a for a in masters(store) if a.seat == "master-2@sw"]
    assert "no session slot for the master, waiting" in actions


def test_a_failed_seat_two_launch_leaves_no_record_and_says_why(store):
    MasterSeats(store.redis).set_count("sw", 2)
    runtime = FakeRuntime()
    tick("sw", store, tasks(("t1", "eng")), runtime, 1)
    (second,) = [a for a in masters(store) if a.seat == "master-2@sw"]
    store.put_agent("sw", replace(second, state="finished"))
    runtime.live.discard(second.name)
    runtime.fail = True
    actions = tick("sw", store, tasks(("t1", "eng")), runtime, 2 + STARTUP_GRACE_MS)
    assert "master spawn failed in seat master-2@sw: herdr down" in actions
    assert not [a for a in masters(store) if a.seat == "master-2@sw" and a.state != "finished"]


@pytest.mark.feature("master-start-keeps-opened-session")
def test_a_seat_two_launch_that_raises_after_its_session_opened_keeps_its_record_and_is_not_filled_twice(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    MasterSeats(store.redis).set_count("sw", 2)
    runtime = FakeRuntime()
    spawn = runtime.spawn

    def opened(config: SwarmConfig, lane: str, name: str, task: dict[str, object]) -> Placed:
        spawn(config, lane, name, task)
        raise SpawnError("the message store timed out")

    monkeypatch.setattr(runtime, "spawn", opened)
    config = store.config("sw")
    actions = master_fill.run("sw", config, store, runtime, {}, 1)
    assert "master spawn failed in seat master-2@sw: the message store timed out" in actions
    [record] = masters(store)
    assert (record.state, record.seat, {record.name}) == ("starting", "master-2@sw", runtime.live)
    master_fill.run("sw", config, store, runtime, {}, 2)
    assert [name for name, _ in runtime.masters] == [record.name]


def test_a_stopping_swarm_launches_no_seat_two_master(store):
    MasterSeats(store.redis).set_count("sw", 2)
    runtime = FakeRuntime()
    assert master_fill.run("sw", store.update("sw", state="stopping"), store, runtime, {}, 1) == []
    assert runtime.masters == []


def test_a_live_seat_two_master_keeps_a_down_lead_from_counting_as_an_outage(store):
    from scripts.inbox.store import InboxStore
    from scripts.swarm import tick_master

    MasterSeats(store.redis).set_count("sw", 2)
    runtime, ledger = FakeRuntime(), tasks()
    tick("sw", store, ledger, runtime, 1)
    (lead,) = [a for a in masters(store) if a.seat == "master@sw"]
    runtime.live.discard(lead.name)
    runtime.full = True
    InboxStore(store.redis).send("operator", "master@sw", "anyone there")
    tick("sw", store, ledger, runtime, 1 + STARTUP_GRACE_MS + 5)
    assert not [note for note in ledger.notes if note.startswith(MASTER_DOWN)]
    assert tick_master.read(store, "sw") == {}


class Recording(FakeRuntime):
    def __init__(self, refusal=""):
        super().__init__()
        self.refusal, self.asked, self.configs = refusal, [], []

    def placement_refusal(self, lane, task):
        self.asked.append((lane, task))
        return self.refusal

    def spawn(self, config, lane, name, task):
        self.configs.append(config)
        return super().spawn(config, lane, name, task)


@pytest.mark.feature("finished-seat-session-ended-before-start")
@pytest.mark.parametrize(
    ("state", "live", "stuck", "launched"),
    [
        ("finished", False, False, 1),
        ("finished", True, False, 1),
        ("finished", True, True, 0),
        ("working", False, False, 0),
        ("working", True, False, 0),
    ],
)
def test_a_seat_is_free_only_once_its_master_finished_and_left(
    store: RedisStore, state: str, live: bool, stuck: bool, launched: int
) -> None:
    MasterSeats(store.redis).set_count("sw", 2)
    store.put_agent("sw", AgentRecord("old", MASTER, "master-2", state=state, seat="master-2@sw"))
    runtime = Recording()
    if live:
        runtime.live.add("old")
    if stuck:
        runtime.duplicates.add("old")
    master_fill.run("sw", store.config("sw"), store, runtime, {}, 1)
    assert len(runtime.masters) == launched
    assert runtime.killed == (["old"] if live and state == "finished" else [])


def test_a_seat_launch_gets_the_swarm_config_and_the_phases_and_hives_its_seat_owns(store):
    seats = MasterSeats(store.redis)
    seats.set_count("sw", 2)
    seats.own_hive("sw", "anton-1", "master-2@sw")
    doc = {"phases": [{"id": "p1"}, {"id": "p2"}]}
    runtime, config = Recording(), store.config("sw")
    master_fill.run("sw", config, store, runtime, doc, 1)
    owned = sorted(item for item, owner in seats.owners("sw", doc).items() if owner == "master-2@sw")
    ((_, task),) = runtime.masters
    assert task["owns"] == owned and "hives/anton-1" in owned and {"p1", "p2"} & set(owned)
    assert runtime.configs == [config]


def test_a_placement_refusal_holds_the_seat_and_says_why(store):
    MasterSeats(store.redis).set_count("sw", 2)
    runtime = Recording("placed on another host")
    assert master_fill.run("sw", store.config("sw"), store, runtime, {}, 1) == ["placed on another host"]
    assert runtime.asked == [(MASTER, {"id": "master-2", "seat": "master-2@sw"})] and runtime.masters == []


@pytest.mark.feature("swarm-session-cap")
def test_no_session_slot_holds_the_seat_and_says_why(store):
    MasterSeats(store.redis).set_count("sw", 2)
    runtime = FakeRuntime(full=True)
    assert master_fill.run("sw", store.config("sw"), store, runtime, {}, 1) == [
        "no session slot for the master, waiting"
    ]


@pytest.mark.feature("swarm-master-skips-host-hold")
def test_a_full_host_never_holds_the_seat(store):
    from unittest.mock import patch

    from scripts.swarm import seat_spawn

    MasterSeats(store.redis).set_count("sw", 2)
    runtime = FakeRuntime()
    with patch.object(seat_spawn, "host_hold", return_value="holding the master spawn") as held:
        master_fill.run("sw", store.config("sw"), store, runtime, {}, 7)
    assert held.call_count == 0 and len(runtime.masters) == 1


class SeatTwoDown(FakeRuntime):
    def __init__(self):
        super().__init__()
        self.down = True

    def spawn(self, config, lane, name, task):
        if self.down and task["id"] == "master-2":
            raise SpawnError("profile canary timeout")
        return super().spawn(config, lane, name, task)


def _seat_two_down(store):
    MasterSeats(store.redis).set_count("sw", 2)
    ledger, runtime = tasks(), SeatTwoDown()
    ledger.phases = [{"id": "p1"}, {"id": "p2"}]
    return ledger, runtime


def _seat_notes(ledger):
    return [note for note in ledger.notes if "master-2@sw" in note]


def test_one_failed_seat_two_launch_raises_no_operator_alarm(store):
    ledger, runtime = _seat_two_down(store)
    tick("sw", store, ledger, runtime, 1)
    assert _seat_notes(ledger) == []


def test_repeated_failed_seat_two_launches_raise_one_alarm_naming_seat_phases_and_error(store):
    ledger, runtime = _seat_two_down(store)
    MasterSeats(store.redis).own_hive("sw", "anton-1", "master-2@sw")
    tick("sw", store, ledger, runtime, 1)
    raised = tick("sw", store, ledger, runtime, 2)
    tick("sw", store, ledger, runtime, 3)
    owners = MasterSeats(store.redis).owners("sw", ledger.state("sw"))
    owned = sorted(phase for phase, owner in owners.items() if owner == "master-2@sw")
    held = ", ".join(owned)
    assert len(owned) >= 2 and _seat_notes(ledger) == [
        master_seat_alarm.DOWN.format(address="master-2@sw", count=2, held=held, error="profile canary timeout")
    ]
    assert "raised the launch alarm of master seat master-2@sw" in raised


def test_an_alarm_for_a_seat_owning_no_phase_says_none(store):
    ledger, runtime = _seat_two_down(store)
    ledger.phases = []
    tick("sw", store, ledger, runtime, 1)
    tick("sw", store, ledger, runtime, 2)
    (note,) = _seat_notes(ledger)
    assert "go unattended: none." in note


def test_a_seat_two_master_that_binds_clears_the_alarm(store):
    ledger, runtime = _seat_two_down(store)
    tick("sw", store, ledger, runtime, 1)
    tick("sw", store, ledger, runtime, 2)
    runtime.down = False
    cleared = tick("sw", store, ledger, runtime, 3)
    tick("sw", store, ledger, runtime, 4)
    owners = MasterSeats(store.redis).owners("sw", ledger.state("sw"))
    held = ", ".join(sorted(phase for phase, owner in owners.items() if owner == "master-2@sw"))
    assert _seat_notes(ledger)[1:] == [master_seat_alarm.BACK.format(address="master-2@sw", held=held)]
    assert "cleared the launch alarm of master seat master-2@sw" in cleared
    assert store.redis.hgetall(store.key("sw", master_seat_alarm.KEY)) == {}
    runtime.down = True
    (second,) = [a for a in masters(store) if a.seat == "master-2@sw"]
    store.put_agent("sw", replace(second, state="finished"))
    runtime.live.discard(second.name)
    tick("sw", store, ledger, runtime, 5 + STARTUP_GRACE_MS)
    assert len(_seat_notes(ledger)) == 2
    tick("sw", store, ledger, runtime, 6 + STARTUP_GRACE_MS)
    assert len(_seat_notes(ledger)) == 3


def test_a_seat_that_leaves_the_count_drops_its_failures(store):
    ledger, runtime = _seat_two_down(store)
    tick("sw", store, ledger, runtime, 1)
    MasterSeats(store.redis).set_count("sw", 1)
    tick("sw", store, ledger, runtime, 2)
    assert store.redis.hgetall(store.key("sw", master_seat_alarm.KEY)) == {}
    MasterSeats(store.redis).set_count("sw", 2)
    tick("sw", store, ledger, runtime, 3)
    assert _seat_notes(ledger) == []


def test_a_seat_that_leaves_the_count_after_its_alarm_closes_the_alarm(store):
    ledger, runtime = _seat_two_down(store)
    tick("sw", store, ledger, runtime, 1)
    tick("sw", store, ledger, runtime, 2)
    MasterSeats(store.redis).set_count("sw", 1)
    closed = tick("sw", store, ledger, runtime, 3)
    assert _seat_notes(ledger)[1:] == [master_seat_alarm.RETIRED.format(address="master-2@sw")]
    assert "closed the launch alarm of retired master seat master-2@sw" in closed
    assert store.redis.hgetall(store.key("sw", master_seat_alarm.KEY)) == {}


def test_a_finished_master_still_live_in_the_seat_does_not_clear_the_alarm(store):
    MasterSeats(store.redis).set_count("sw", 2)
    ledger, runtime = tasks(), FakeRuntime()
    for _ in range(2):
        master_seat_alarm.failed(store, "sw", "master-2", "profile canary timeout")
    master_seat_alarm.run("sw", store, ledger, runtime, {})
    store.put_agent("sw", AgentRecord("ghost", MASTER, "master-2", state="finished", seat="master-2@sw"))
    runtime.live.add("ghost")
    assert master_seat_alarm.run("sw", store, ledger, runtime, {}) == []
    assert len(_seat_notes(ledger)) == 1
    assert store.redis.hget(store.key("sw", master_seat_alarm.KEY), "master-2")


def _stuck_seat_two(store: RedisStore, started_at: int) -> tuple[AgentRecord, str]:
    from scripts.inbox.store import InboxStore

    MasterSeats(store.redis).set_count("sw", 2)
    stuck = AgentRecord(
        "master@a1b2c3-0009",
        MASTER,
        "master-2",
        started_at=started_at,
        state="starting",
        seat="master-2@sw",
        launched_at=started_at,
    )
    store.put_agent("sw", stuck)
    item = InboxStore(store.redis).send("engineer@a1b2c3-0001", "master-2@sw", "a question for seat two")
    return stuck, item.id


def test_a_seat_two_master_starting_with_no_pane_past_its_deadline_is_retired_and_its_items_go_to_the_front_door(
    store: RedisStore,
) -> None:
    from scripts.inbox.store import InboxStore
    from scripts.swarm import master_start

    stuck, item_id = _stuck_seat_two(store, 1)
    runtime = FakeRuntime()
    actions = tick("sw", store, tasks(("t1", "eng")), runtime, master_start.DEADLINE_MS + 1)
    assert stuck.name not in {a.name for a in masters(store) if a.state != "finished"}
    assert f"retired stuck master {stuck.name} in seat master-2@sw" in actions
    assert item_id in {item.id for item in InboxStore(store.redis).inbox("master@sw")}
    (refilled,) = [a for a in masters(store) if a.seat == "master-2@sw" and a.state != "finished"]
    assert refilled.name != stuck.name and refilled.name in runtime.live


def test_a_seat_two_master_starting_with_no_pane_inside_its_deadline_keeps_its_seat(store: RedisStore) -> None:
    from scripts.inbox.store import InboxStore

    stuck, item_id = _stuck_seat_two(store, 1)
    tick("sw", store, tasks(("t1", "eng")), FakeRuntime(), 2)
    held = [(a.name, a.state) for a in masters(store) if a.seat == "master-2@sw"]
    assert held == [(stuck.name, "starting")]
    assert item_id in {item.id for item in InboxStore(store.redis).inbox("master-2@sw")}


def _seat_record(name: str, seat: str, launched_at: int) -> AgentRecord:
    return AgentRecord(name, MASTER, "master-2", started_at=1, state="starting", seat=seat, launched_at=launched_at)


def test_a_stuck_seat_master_is_timed_from_its_launch_and_the_lead_is_never_stuck() -> None:
    from scripts.swarm import master_start

    agent = _seat_record("master@a1b2c3-0009", "master-2@sw", 1000)
    deadline = master_start.deadline_ms(agent)
    assert not master_fill.stuck("sw", agent, 1000 + deadline - 1)
    assert master_fill.stuck("sw", agent, 1000 + deadline)
    assert not master_fill.stuck("sw", replace(agent, seat="master@sw"), 1000 + deadline)


def test_retiring_a_live_stuck_seat_master_kills_it_with_its_scratch_homes_and_moves_its_items(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.inbox.store import InboxStore
    from scripts.swarm import master_start, reaper
    from scripts.swarm_v2.masters_channel import SWARM

    monkeypatch.setattr(reaper, "scratch_homes", lambda slug, task: [f"{slug}/{task}"])
    stuck = _seat_record("master@a1b2c3-0009", "master-2@sw", 1)
    gone = _seat_record("master@a1b2c3-0008", "master-3@sw", 1)
    lead = _seat_record("master@a1b2c3-0007", "master@sw", 1)
    store.put_agent("sw", stuck)
    inbox = InboxStore(store.redis)
    item_id = inbox.send("engineer@a1b2c3-0001", "master-2@sw", "a question for seat two").id
    for record in (gone, lead):
        store.put_agent("sw", record)
    runtime = FakeRuntime()
    runtime.live.add(stuck.name)
    actions = master_fill.retire_stuck("sw", store, runtime, 1 + master_start.deadline_ms(stuck))
    assert sorted(actions) == [
        f"retired stuck master {gone.name} in seat master-3@sw",
        f"retired stuck master {stuck.name} in seat master-2@sw",
    ]
    assert (runtime.killed, runtime.homes) == (
        [stuck.name],
        {stuck.name: ["sw/master-2"], gone.name: ["sw/master-2"]},
    )
    assert {a.name for a in store.agents("sw")} == {lead.name}
    moved = inbox.get(item_id)
    assert (moved.address, moved.reason) == ("master@sw", f"master {stuck.name} never started")
    assert inbox.history(item_id)[-1]["by"] == SWARM


def test_a_stuck_seat_master_its_runtime_cannot_retire_keeps_its_record_and_items(store: RedisStore) -> None:
    from scripts.inbox.store import InboxStore
    from scripts.swarm import master_start

    first = _seat_record("master@a1b2c3-0008", "master-2@sw", 1)
    second = _seat_record("master@a1b2c3-0009", "master-3@sw", 1)
    store.put_agent("sw", first)
    inbox = InboxStore(store.redis)
    item_id = inbox.send("engineer@a1b2c3-0001", "master-2@sw", "a question for seat two").id
    store.put_agent("sw", second)
    runtime = FakeRuntime()
    runtime.live |= {first.name, second.name}
    runtime.stuck |= {first.name, second.name}
    actions = master_fill.retire_stuck("sw", store, runtime, 1 + master_start.deadline_ms(first))
    assert sorted(actions) == [
        f"could not retire stuck master {first.name}, retrying next tick",
        f"could not retire stuck master {second.name}, retrying next tick",
    ]
    assert {a.name for a in store.agents("sw")} == {first.name, second.name}
    assert inbox.get(item_id).address == "master-2@sw"


@pytest.mark.feature("master-retire-moves-mail-of-every-inbox")
def test_a_stuck_seat_master_placed_on_a_hive_leaves_its_message_with_the_front_door_once(store: RedisStore) -> None:
    from scripts.hive import auth
    from scripts.inbox.store import InboxStore
    from scripts.swarm import master_start

    store.redis.hset(f"{auth.PREFIX}:member:m1", mapping={"name": "m1", "ledger": "digest"})
    store.redis.sadd(auth.INDEX, "m1")
    stuck = replace(_seat_record(store.names.next("sw", "master"), "master-2@sw", 1), hive="m1")
    store.start_execution("sw", stuck)
    store.seats.occupy("master-2@sw", stuck.name, 1)
    item = InboxStore(store.redis).send("engineer@a1b2c3-0001", "master-2@sw", "a question for seat two")
    assert [row.id for row in InboxStore(store.redis, world="m1").pending_items("master-2@sw")] == [item.id]

    master_fill.retire_stuck("sw", store, FakeRuntime(), 1 + master_start.deadline_ms(stuck))

    held = [
        (world.world, row.id, row.address, row.state)
        for world in InboxStore(store.redis).worlds()
        for address in ("master@sw", "master-2@sw")
        for row in world.inbox(address)
    ]
    assert held == [("", item.id, "master@sw", "pending")]
