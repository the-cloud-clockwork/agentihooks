"""Wakes and the standing seat crons go to the slave; the master keeps one timer, the hourly safety check."""

from dataclasses import replace
from typing import Any

import pytest

from scripts.events.redis_state import RedisStateStore
from scripts.inbox.store import InboxStore
from scripts.scheduler.slots import InboxSlot
from scripts.swarm import master_wake, prompt, seat_crons
from scripts.swarm.store import MASTER, SLAVE, AgentRecord
from tests.swarm import test_master_wake as wakes
from tests.swarm.test_master_wake import setup  # noqa: F401
from tests.swarm.test_seat_crons import (  # noqa: F401
    COMPLETION,
    NUDGE,
    SEAT,
    SLUG,
    aimed,
    by_hand,
    created,
    duty_tools,
    env,
    fake_scheduler,
    run,
    schedules,
)

pytestmark = pytest.mark.unit

SLAVE_SEAT = "slave@sw"
SLAVE_NAME = "slave@a1b2c3-0002"
RETIRED_REPORT = "9,39 * * * *"


@pytest.mark.feature("slave-takes-seat-crons")
def test_start_aims_the_standing_crons_at_the_slave_and_keeps_the_safety_nudge_with_the_master(env: Any) -> None:  # noqa: F811
    created()
    assert run(SLUG, "start") == 0
    assert schedules(SEAT) == [NUDGE]
    assert schedules(SLAVE_SEAT) == [COMPLETION]


@pytest.mark.feature("slave-takes-seat-crons")
@pytest.mark.parametrize("owner", [seat_crons.OWNER, "master@323133-0991"])
def test_a_completion_cron_left_on_the_master_seat_moves_to_the_slave(env: Any, owner: str) -> None:  # noqa: F811
    created()
    by_hand(COMPLETION, SEAT, owner)
    assert run(SLUG, "start") == 0
    assert schedules(SEAT) == [NUDGE]
    assert schedules(SLAVE_SEAT) == [COMPLETION]


@pytest.mark.feature("slave-takes-seat-crons")
def test_stop_cancels_the_crons_on_both_seats(env: Any) -> None:  # noqa: F811
    created()
    run(SLUG, "start")
    assert run(SLUG, "stop") == 0
    assert schedules(SEAT) == schedules(SLAVE_SEAT) == []


@pytest.mark.feature("slave-takes-seat-crons")
def test_a_placed_slave_gets_no_report_cron_and_loses_an_old_one(env: Any) -> None:  # noqa: F811
    created()
    by_hand(RETIRED_REPORT, "slave-2@sw", seat_crons.OWNER)
    seat_crons.on_slave_placed(SLUG, "slave-2@sw")
    assert schedules("slave-2@sw") == []


@pytest.mark.feature("slave-takes-seat-crons")
def test_the_safety_nudge_seat_cron_stays_with_the_master_while_its_slave_is_live(env: Any) -> None:  # noqa: F811
    store = env[0]
    created()
    store.put_agent(SLUG, AgentRecord(SLAVE_NAME, SLAVE, "", seat=SLAVE_SEAT, state="working"))
    store.seats.occupy(SLAVE_SEAT, SLAVE_NAME, at=1)
    event = {"kind": "cron", "owner": seat_crons.SAFETY_OWNER, "payload": "Safety Nudge"}
    InboxSlot(SEAT).deliver(event, "nudge-delivery", RedisStateStore(store.redis, "scheduler"))
    inbox = InboxStore(store.redis)
    assert [item.text for item in inbox.pending_items(SEAT)] == ["Safety Nudge"]
    assert inbox.pending_items(SLAVE_SEAT) == []


@pytest.mark.feature("slave-takes-seat-crons")
def test_the_front_door_slave_prompt_names_the_crons_aimed_at_its_seat() -> None:
    built = prompt.build_slave("sw", "/repo", SLAVE_NAME, {"id": "slave", "title": "slave of master sw-master-1"})
    assert "The standing seat crons aimed at your seat: Progress email due check, Resource check," in built
    assert "Master loop" not in built and "Progress stall drive" not in built
    assert "Safety Nudge" not in built


@pytest.mark.feature("slave-takes-seat-crons")
def test_a_backend_slave_prompt_says_no_standing_cron_reaches_it() -> None:
    built = prompt.build_slave("sw", "/repo", SLAVE_NAME, {"id": "slave-2", "title": "slave of master two"})
    assert "The standing seat crons go to the front door slave seat slave@sw, so none reach you." in built


def _live_slave(setup: Any) -> AgentRecord:  # noqa: F811
    store, _, runtime, _, _ = setup
    slave = AgentRecord(
        SLAVE_NAME, SLAVE, "", seat=SLAVE_SEAT, pane_id="w1:s1", harness="claude", started_at=1, state="working"
    )
    store.put_agent("sw", slave)
    store.seats.occupy(SLAVE_SEAT, slave.name, at=1)
    runtime.live.add(slave.name)
    runtime.statuses[slave.name] = "idle"
    return slave


@pytest.mark.feature("slave-takes-master-wakes")
def test_the_tick_wakes_the_live_slave_instead_of_its_master(setup: Any) -> None:  # noqa: F811
    store, master, runtime, doc, _ = setup
    slave = _live_slave(setup)
    runtime.statuses[master.name] = "working"
    doc["followups"] = [{"id": "f", "done": False}]
    assert wakes.run(setup, wakes.START) == []
    assert wakes.run(setup, wakes.START + wakes.WINDOW) == [
        f"sent idle slave {slave.name} the backstop through its inbox to work waiting Priorities"
    ]
    inbox = InboxStore(store.redis)
    assert [item.text for item in inbox.pending_items(SLAVE_SEAT)] == [master_wake.PROMPT]
    assert inbox.pending_items(SEAT) == []


@pytest.mark.feature("slave-takes-master-wakes")
def test_the_tick_wakes_the_master_when_no_slave_is_live(setup: Any) -> None:  # noqa: F811
    store, master, runtime, doc, _ = setup
    slave = _live_slave(setup)
    runtime.live.discard(slave.name)
    doc["followups"] = [{"id": "f", "done": False}]
    assert wakes.run(setup, wakes.START) == []
    assert wakes.run(setup, wakes.START + wakes.WINDOW) == wakes.woke(master.name)
    assert master.lane == MASTER


@pytest.mark.feature("slave-takes-master-wakes")
def test_the_tick_wakes_the_master_while_its_slave_is_still_starting(setup: Any) -> None:  # noqa: F811
    store, master, _, doc, _ = setup
    slave = _live_slave(setup)
    store.put_agent("sw", replace(slave, state="starting"))
    doc["followups"] = [{"id": "f", "done": False}]
    assert wakes.run(setup, wakes.START) == []
    assert wakes.run(setup, wakes.START + wakes.WINDOW) == wakes.woke(master.name)


def _seated_slave(store: Any) -> None:
    store.put_agent(SLUG, AgentRecord(SLAVE_NAME, SLAVE, "", seat=SLAVE_SEAT, state="working"))
    store.seats.occupy(SLAVE_SEAT, SLAVE_NAME, at=1)


def _cron(store: Any, seat: str, owner: str) -> None:
    event = {"kind": "cron", "owner": owner, "payload": "seat cron"}
    InboxSlot(seat).deliver(event, f"delivery-{seat}-{owner}", RedisStateStore(store.redis, "scheduler"))


@pytest.mark.feature("slave-takes-seat-crons")
def test_a_code_owned_cron_still_on_the_master_seat_reaches_the_live_slave(env: Any) -> None:  # noqa: F811
    store = env[0]
    created()
    _seated_slave(store)
    _cron(store, SEAT, seat_crons.OWNER)
    inbox = InboxStore(store.redis)
    assert [item.text for item in inbox.pending_items(SLAVE_SEAT)] == ["seat cron"]
    assert inbox.pending_items(SEAT) == []


@pytest.mark.feature("slave-takes-seat-crons")
def test_a_slave_seat_item_goes_to_the_front_door_master_while_no_slave_is_live(env: Any) -> None:  # noqa: F811
    store = env[0]
    created()
    _cron(store, SLAVE_SEAT, seat_crons.OWNER)
    InboxStore(store.redis).send("swarm", SLAVE_SEAT, "finding count")
    inbox = InboxStore(store.redis)
    assert sorted(item.text for item in inbox.pending_items(SEAT)) == ["finding count", "seat cron"]
    assert inbox.pending_items(SLAVE_SEAT) == []


@pytest.mark.feature("slave-takes-seat-crons")
def test_placing_the_front_door_slave_runs_no_ensure_and_a_left_cron_still_reaches_it(
    env: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = env[0]
    created()
    run(SLUG, "start")
    by_hand(COMPLETION, SEAT, seat_crons.OWNER)

    def refused(*args: Any) -> list[str]:
        raise AssertionError("ensure ran on slave placement")

    monkeypatch.setattr(seat_crons, "ensure", refused)
    _seated_slave(store)
    seat_crons.on_slave_placed(SLUG, SLAVE_SEAT)
    assert sorted(schedules(SEAT)) == sorted([COMPLETION, NUDGE])
    _cron(store, SEAT, seat_crons.OWNER)
    assert _crons_at(store, SLAVE_SEAT) == ["seat cron"]
    assert _crons_at(store, SEAT) == []


def _crons_at(store: Any, seat: str) -> list[str]:
    return [item.text for item in InboxStore(store.redis).pending_items(seat) if item.text == "seat cron"]


@pytest.mark.feature("slave-takes-seat-crons")
def test_a_hand_made_safety_nudge_is_replaced_by_the_masters_own_timer(env: Any) -> None:  # noqa: F811
    store = env[0]
    created()
    hand = by_hand(NUDGE, SEAT, "master@323133-0991")
    assert run(SLUG, "start") == 0
    [nudge] = [view for view in aimed(SEAT) if view["expression"] == NUDGE]
    assert nudge["owner"] == seat_crons.SAFETY_OWNER
    assert seat_crons.scheduler(SLUG).get(hand).state == "cancelled"
    _seated_slave(store)
    _cron(store, SEAT, nudge["owner"])
    assert _crons_at(store, SEAT) == ["seat cron"]
    assert _crons_at(store, SLAVE_SEAT) == []


@pytest.mark.feature("slave-takes-seat-crons")
def test_a_retiring_slave_keeps_the_standing_crons_on_its_seat(env: Any) -> None:  # noqa: F811
    created()
    run(SLUG, "start")
    by_hand(NUDGE, SLAVE_SEAT, SLAVE_NAME)
    seat_crons.on_slave_retired(SLUG, SLAVE_SEAT)
    assert schedules(SLAVE_SEAT) == [COMPLETION]
    assert schedules(SEAT) == [NUDGE]
