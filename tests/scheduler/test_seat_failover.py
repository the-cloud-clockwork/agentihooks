"""Every seat cron class outlives the scheduler that serves it and the master it is aimed at: those the code declares, a
relay made by hand and one on a single date a year. The survivors find the swarm's one seat cron document, and each due
slot reaches its seat once, under the receipt the lost holder claimed. The world runs on its own clock."""

import asyncio
import time
import uuid
from collections.abc import Callable
from itertools import count
from pathlib import Path
from typing import Any

import pytest

from scripts.events.redis_state import RedisStateStore
from scripts.feature_checks import seat_cron_slot
from scripts.inbox.store import InboxStore, now_ms
from scripts.scheduler import commands, lease
from scripts.scheduler.core import ABANDONED_S, PROCESS_OWNER, Scheduler
from scripts.scheduler.lease import LEASE_SECONDS
from scripts.scheduler.model import next_due
from scripts.scheduler.slots import InboxSlot
from scripts.swarm import seat_crons
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig

pytestmark = pytest.mark.unit

SLUG = "sw"
SEAT = "master@sw"
SLAVE = "slave@sw"
T0 = 1_800_000_000.0
RELAY = "*/20 * * * *"
YEARLY = "10 0 2 12 *"
BY_HAND = {YEARLY: "America/New_York", RELAY: "UTC"}
CLASSES = sorted([*BY_HAND, *(cron.expression for cron in seat_crons.CRONS)])
REWORDED = {seat_crons.EMAIL_CHECK}
Row = dict[str, Any]
Step = Callable[[int, Callable[[], None]], None]


class Killed(BaseException):
    """The holder's process ends here, with none of its handlers run."""


class World:
    """One swarm store, its seat cron document holding every class, the hosts that share it and the time they read.
    The document keeps the crons made by hand first, the yearly one before the relay."""

    def __init__(self, home: Path) -> None:
        from tests.store_double import StoreDouble

        self.now = T0
        self.home = home
        self.redis: Any = StoreDouble()
        self.store = RedisStore(self.redis)

    def fill(self) -> None:
        self.store.create(SwarmConfig(SLUG, "/repo", 2, 1))
        workstation = self.host("workstation")
        for expression, timezone in BY_HAND.items():
            commands.add_cron(
                workstation,
                "master@323133-1602",
                InboxSlot(SEAT),
                f"by hand {expression}",
                expression=expression,
                timezone=timezone,
            )
        self.ensure(self.home)
        self.back_up(workstation, 0)

    def host(self, machine: str) -> Scheduler:
        """A host's own scheduler, which holds the swarm among those it backs up."""
        made = Scheduler(RedisStateStore(self.redis, "scheduler"), machine=machine)
        made.change(lambda kept: kept.setdefault(seat_crons.SERVED, {}).update({SLUG: True}))
        return made

    @property
    def swarm(self) -> Scheduler:
        return seat_crons.document(self.store, SLUG)

    def ensure(self, home: Path) -> None:
        seat_crons.ensure(self.swarm, self.store.config(SLUG), home)

    def tick(self) -> list[str]:
        return seat_crons.fire(self.store, SLUG, self.now)

    def back_up(self, host: Scheduler, now: float | None = None) -> None:
        seat_crons.serve(host, now=self.now if now is None else now)

    def rows(self) -> dict[str, Row]:
        """The open rows by expression, each class once."""
        found = [row for row in self.swarm.records() if row["state"] in commands.OPEN]
        assert sorted(row["expression"] for row in found) == CLASSES
        return {row["expression"]: row for row in found}

    def sleep_past_every_due(self) -> None:
        """Every class is due now, and all but the yearly one missed many runs."""
        self.now = max(row["due"] for row in self.rows().values())

    def items(self) -> list[str]:
        inbox = InboxStore(self.redis)
        return sorted(item.id for seat in (SEAT, SLAVE) for item in inbox.inbox(seat))

    def claimed(self) -> list[str]:
        """The receipt of every slot of the interrupted pass, delivered or still pending."""
        pending = [row["pending"] for row in self.rows().values() if row["state"] == "pending"]
        return sorted({*self.items(), *(f"{one['id']}:{slot['id']}" for one in pending for slot in one["slots"])})

    def settled(self) -> None:
        """Every class waits for its first run from now on and nobody holds the document."""
        assert {expression: (row["state"], row["due"]) for expression, row in self.rows().items()} == {
            expression: ("active", next_due(expression, BY_HAND.get(expression, "UTC"), self.now))
            for expression in CLASSES
        }
        assert "lease" not in self.swarm.document()


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> World:
    def nothing(cron: seat_crons.SeatCron, where: seat_crons.Place) -> list[str]:
        return []

    made, ids = World(tmp_path), count(1)
    monkeypatch.setattr(time, "time", lambda: made.now)
    monkeypatch.setattr(uuid, "uuid4", lambda: uuid.UUID(int=next(ids)))
    monkeypatch.setattr(seat_crons, "lacking", nothing)
    made.fill()
    return made


def _on_delivery(monkeypatch: pytest.MonkeyPatch, step: Step) -> list[str]:
    """Hand every seat delivery to step with its number and the real delivery, and return the receipts tried."""
    deliver = InboxSlot.deliver
    tried: list[str] = []

    def watched(slot: InboxSlot, event: Row, delivery_id: str, state: Any) -> None:
        tried.append(delivery_id)
        step(len(tried), lambda: deliver(slot, event, delivery_id, state))

    monkeypatch.setattr(InboxSlot, "deliver", watched)
    return tried


def _kill(world: World, monkeypatch: pytest.MonkeyPatch, last: int, *, accepted: bool) -> None:
    """The tick dies on its last delivery, before or after the inbox took it, and leaves its lease behind."""

    def die(number: int, deliver: Callable[[], None]) -> None:
        if number < last or accepted:
            deliver()
        if number == last:
            raise Killed

    def left(state: Any, held: lease.Lease) -> None:
        return None

    with monkeypatch.context() as fault:
        _on_delivery(fault, die)
        fault.setattr(lease, "release", left)
        with pytest.raises(Killed):
            world.tick()
    assert "lease" in world.swarm.document()


@pytest.mark.feature("seat-crons-swarm-document")
def test_a_scheduler_that_finds_the_document_held_leaves_every_seat_cron_to_its_holder(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    holder, contender = world.host("workstation"), world.host("hive")
    world.sleep_past_every_due()

    def contend(number: int, deliver: Callable[[], None]) -> None:
        if number == 2:
            world.back_up(contender)
            assert world.tick() == []
            assert len(tried) == 2
        deliver()

    tried = _on_delivery(monkeypatch, contend)
    world.back_up(holder)

    assert len(tried) == len(CLASSES)
    assert world.items() == sorted(tried)
    world.settled()


@pytest.mark.feature("seat-crons-swarm-document")
@pytest.mark.parametrize(("survivor", "wait"), [("tick", LEASE_SECONDS), ("host", seat_crons.BACKUP_S)])
@pytest.mark.parametrize("accepted", [False, True])
def test_a_survivor_delivers_what_a_killed_holder_claimed_under_the_same_receipts(
    world: World, monkeypatch: pytest.MonkeyPatch, survivor: str, wait: int, accepted: bool
) -> None:
    host = world.host("hive")
    world.sleep_past_every_due()
    _kill(world, monkeypatch, 2, accepted=accepted)
    claimed, delivered = world.claimed(), world.items()
    assert (len(claimed), len(delivered)) == (len(CLASSES), 1 + accepted)

    def take_over() -> None:
        if survivor == "tick":
            world.tick()
        else:
            world.back_up(host)

    world.now += wait - 1
    take_over()
    assert world.items() == delivered

    world.now += 1
    take_over()
    assert world.items() == claimed
    world.settled()


@pytest.mark.feature("seat-crons-swarm-document")
async def test_a_drained_runner_ends_its_pass_and_leaves_the_next_slots_to_the_tick_at_once(
    world: World, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from scripts.scheduler import service

    monkeypatch.setattr(service, "runtime_dir", lambda *_args: tmp_path)
    runner = world.host("workstation")
    world.sleep_past_every_due()
    stop, loop = asyncio.Event(), asyncio.get_running_loop()

    def drain(number: int, deliver: Callable[[], None]) -> None:
        if number == 1:
            loop.call_soon_threadsafe(stop.set)
        deliver()

    tried = _on_delivery(monkeypatch, drain)
    assert await service.run(runner, stop) is False

    assert len(tried) == len(CLASSES)
    assert world.items() == sorted(tried)
    world.settled()

    world.sleep_past_every_due()
    assert world.tick() == [f"fired {len(CLASSES)} seat crons of {SLUG}"]
    assert len(set(tried)) == 2 * len(CLASSES)
    world.settled()


@pytest.mark.feature("seat-crons-swarm-document")
def test_a_holder_that_lost_its_lease_delivers_and_acknowledges_nothing_more(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    stale = world.host("workstation")
    world.sleep_past_every_due()
    claimed: list[str] = []

    def overtaken(number: int, deliver: Callable[[], None]) -> None:
        if number == 2:
            claimed.extend(world.claimed())
            world.now += LEASE_SECONDS
            world.tick()
            world.settled()
        deliver()

    tried = _on_delivery(monkeypatch, overtaken)
    world.back_up(stale)

    assert len(claimed) == len(CLASSES)
    assert world.items() == claimed
    assert len(tried) == len(CLASSES) + 1
    world.settled()

    world.now += seat_crons.BACKUP_S - 1
    world.back_up(stale)
    assert world.items() == claimed


@pytest.mark.feature("seat-crons-swarm-document")
def test_a_restart_keeps_every_row_and_folds_missed_runs_into_one(world: World) -> None:
    before = world.rows()

    world.ensure(world.home)
    world.back_up(world.host("workstation"))

    assert world.rows() == before
    assert before[YEARLY]["timezone"] == "America/New_York"
    assert before[YEARLY]["due"] == next_due(YEARLY, "America/New_York", T0)

    world.sleep_past_every_due()
    assert world.now == before[YEARLY]["due"]
    world.now -= 1
    assert world.tick() == [f"fired {len(CLASSES) - 1} seat crons of {SLUG}"]
    assert len(world.items()) == len(CLASSES) - 1
    assert world.rows()[YEARLY] == before[YEARLY]

    world.now += 1
    assert world.tick() == [f"fired 1 seat crons of {SLUG}"]
    assert len(world.items()) == len(CLASSES)
    world.settled()


@pytest.mark.feature("seat-crons-swarm-document")
def test_the_next_master_and_slave_get_the_slots_claimed_before_the_hand_over(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def seated(turn: int) -> None:
        for seat, lane in ((SEAT, "master"), (SLAVE, "slave")):
            name = f"sw-{lane}-{turn}"
            world.store.put_agent(SLUG, AgentRecord(name, lane, lane, seat=seat))
            world.store.seats.occupy(seat, name, now_ms())

    seated(1)
    world.sleep_past_every_due()
    _kill(world, monkeypatch, 2, accepted=False)
    claimed = world.claimed()
    world.now += LEASE_SECONDS
    seated(2)

    world.tick()

    inbox = InboxStore(world.redis)
    master, slave = ([item.id for item in inbox.pending_mail(f"sw-{lane}-2")] for lane in ("master", "slave"))
    assert sorted(master + slave) == claimed
    assert len(master) == sum(cron.master for cron in seat_crons.CRONS)


@pytest.mark.feature("seat-crons-swarm-document")
@pytest.mark.parametrize("left", ["overdue", "claimed", "accepted"])
def test_a_master_that_joins_from_another_home_keeps_the_slots_whose_texts_it_replaces(
    world: World, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, left: str
) -> None:
    world.sleep_past_every_due()
    if left != "overdue":
        _kill(world, monkeypatch, 3, accepted=left == "accepted")
    for expression in REWORDED:
        world.swarm.update(world.rows()[expression]["id"], lambda row: row.update(payload="an older text"))
    old, claimed = world.rows(), world.claimed()

    world.ensure(tmp_path / "other")

    new = world.rows()
    changed = {expression for expression in CLASSES if new[expression]["payload"] != old[expression]["payload"]}
    assert changed == REWORDED
    assert {expression for expression in CLASSES if new[expression]["id"] != old[expression]["id"]} == REWORDED
    assert {key: (row["state"], row["due"]) for key, row in new.items() if row["state"] == "active"} == {
        key: (row["state"], row["due"]) for key, row in old.items() if row["state"] == "active"
    }
    assert world.claimed() == claimed

    world.now += LEASE_SECONDS
    world.tick()

    assert len(world.items()) == len(CLASSES)
    assert left == "overdue" or world.items() == claimed
    world.settled()


@pytest.mark.feature("seat-crons-swarm-document")
def test_a_tick_that_fires_the_overdue_slots_while_a_master_joins_doubles_none(
    world: World, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    world.sleep_past_every_due()
    drop, settle = (getattr(seat_crons, name) for name in ("_drop", "_settle"))
    settling: list[str] = []
    fired: list[str] = []

    def settled(on: Scheduler, seat: str, cron: seat_crons.SeatCron, text: str, found: list[Row]) -> None:
        settling.append(cron.expression)
        settle(on, seat, cron, text, found)

    def ticked(on: Scheduler, views: list[Row]) -> None:
        if settling and not fired:
            fired.extend(world.tick())
        drop(on, views)

    monkeypatch.setattr(seat_crons, "_settle", settled)
    monkeypatch.setattr(seat_crons, "_drop", ticked)
    world.ensure(tmp_path / "other")
    world.tick()

    assert fired == [f"fired {len(CLASSES)} seat crons of {SLUG}"]
    assert len(world.items()) == len(CLASSES)
    world.settled()


@pytest.mark.feature("seat-crons-swarm-document")
def test_a_survivor_collects_its_own_finished_work_and_never_the_lost_hosts(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.hive import run_collect

    polled: list[str] = []

    def poll(redis: Any, key: str) -> list[str]:
        polled.append(key)
        return []

    monkeypatch.setattr(run_collect, "poll", poll)
    lost, survivor = world.host("workstation"), world.host("hive")
    world.sleep_past_every_due()
    for host in (lost, survivor):
        timer = host.timer(owner=PROCESS_OWNER, payload="wait", at=world.now - ABANDONED_S)
        timer.start()
        host.update(timer.id, lambda row: row.update(state="fired"))
    kept = lost.document()

    world.back_up(survivor)
    survivor.run_due()
    survivor.collect_runs()

    assert len(world.items()) == len(CLASSES)
    assert lost.document() == kept and len(kept["entries"]) == 1
    assert survivor.records() == []
    assert polled == [survivor.key(run_collect.SENT)]


@pytest.mark.feature("seat-crons-swarm-document")
@pytest.mark.parametrize("lost", ["", "_take", "_carry"])
def test_the_registered_check_fails_once_a_replaced_seat_cron_loses_its_slot(
    monkeypatch: pytest.MonkeyPatch, lost: str
) -> None:
    from scripts.swarm import fresh_proof

    def nothing(older: Row, row: Row) -> None:
        return None

    if lost:
        monkeypatch.setattr(seat_crons, lost, nothing)

    assert fresh_proof.CHECKS["seat-cron-slot-kept"] is seat_cron_slot.kept
    assert seat_cron_slot.kept() is not bool(lost)
