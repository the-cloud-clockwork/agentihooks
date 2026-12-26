"""A swarm stop that meets the setup lock of a master that died leaves the seat crons; the scheduler pass of a host
that serves the swarm cancels them once that lock ran out, and fires none of them meanwhile."""

import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest

from scripts.events.redis_state import RedisStateStore
from scripts.feature_checks import seat_crons_after_stop
from scripts.inbox.store import InboxStore
from scripts.scheduler import commands, lease
from scripts.scheduler.core import Scheduler
from scripts.scheduler.lease import LEASE_SECONDS
from scripts.scheduler.slots import InboxSlot
from scripts.swarm import fresh_proof, seat_crons
from scripts.swarm.store import RedisStore, SwarmConfig

pytestmark = pytest.mark.unit

SLUG = "sw"
OTHER = "other"
SEATS = ("master@sw", "slave@sw")
OTHER_SEAT = "master@other"
OWNER = "master@323133-1602"
EVERY_MINUTE = "* * * * *"
T0 = 1_800_000_000.0
on_stop = seat_crons.on_stop


class World:
    """Two swarms with seat crons due every minute, one host that serves both, and the time they read."""

    def __init__(self) -> None:
        from tests.store_double import StoreDouble

        self.now = T0
        self.redis: Any = StoreDouble()
        self.store = RedisStore(self.redis)
        self.machine = Scheduler(RedisStateStore(self.redis, "scheduler"), machine="workstation")
        for slug, seats in ((SLUG, SEATS), (OTHER, (OTHER_SEAT,))):
            self.store.create(SwarmConfig(slug, "/repo", 2, 1))
            self.serves(slug)
            for seat in seats:
                self.add(slug, seat)

    def serves(self, slug: str) -> None:
        self.machine.change(lambda kept: kept.setdefault(seat_crons.SERVED, {}).update({slug: True}))

    def document(self, slug: str = SLUG) -> Scheduler:
        return seat_crons.document(self.store, slug)

    def add(self, slug: str, seat: str) -> None:
        commands.add_cron(self.document(slug), OWNER, InboxSlot(seat), "check", expression=EVERY_MINUTE, now=self.now)

    def lock(self) -> lease.Lease:
        """The setup lock, taken now by a master that never releases it."""
        on = self.document()
        return lease.acquire(on.state, on.name(seat_crons.LOCK))

    def sleep(self, seconds: float) -> None:
        self.now += seconds

    def served_at(self, now: float) -> None:
        self.now = now
        seat_crons.serve(self.machine, now=now)

    def open(self, slug: str = SLUG) -> int:
        return len(commands.entries(self.document(slug), "cron"))

    def items(self, *seats: str) -> int:
        inbox = InboxStore(self.redis)
        return sum(len(inbox.inbox(seat)) for seat in seats)


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> World:
    made = World()
    monkeypatch.setattr(time, "time", lambda: made.now)
    monkeypatch.setattr(time, "monotonic", lambda: made.now)
    monkeypatch.setattr(time, "sleep", made.sleep)
    monkeypatch.setattr(commands, "connect", lambda: made.machine)
    return made


@pytest.mark.feature("seat-crons-swarm-document")
@pytest.mark.parametrize("state", ["stopping", "stopped"])
def test_the_crons_a_stop_left_behind_a_dead_masters_lock_are_cancelled_once_it_ran_out(
    world: World, capsys: pytest.CaptureFixture[str], state: str
) -> None:
    commands.add_timer(world.document(), OWNER, InboxSlot(SEATS[0]), "look again", at=T0 + 120, now=T0)
    world.lock()
    world.store.update(SLUG, state=state)
    on_stop(SLUG)
    assert "warning: the master seat crons of sw were not cancelled: " in capsys.readouterr().err
    assert world.now < T0 + LEASE_SECONDS

    world.served_at(T0 + LEASE_SECONDS - 1)
    assert (world.open(), world.items(*SEATS)) == (2, 0)
    assert (world.open(OTHER), world.items(OTHER_SEAT)) == (1, 1)

    world.served_at(T0 + LEASE_SECONDS)
    assert (world.open(), world.items(*SEATS)) == (0, 0)

    world.served_at(T0 + 120)
    assert world.items(*SEATS) == 1
    assert (world.open(OTHER), world.items(OTHER_SEAT)) == (1, 2)


@pytest.mark.feature("seat-crons-swarm-document")
def test_a_lock_that_stays_held_holds_back_every_cron_of_the_stopped_swarm(world: World) -> None:
    held = world.lock()
    world.store.update(SLUG, state="stopped")
    for second in range(10, 200, 10):
        world.now = T0 + second
        lease.renew(world.document().state, held)
        world.served_at(world.now)
    assert (world.open(), world.items(*SEATS)) == (2, 0)
    assert world.items(OTHER_SEAT) == 3


@pytest.mark.feature("seat-crons-swarm-document")
@pytest.mark.parametrize("state", ["running", "paused"])
def test_the_crons_of_a_live_swarm_stay_and_fire_with_its_setup_lock_held_or_run_out(world: World, state: str) -> None:
    world.lock()
    world.store.update(SLUG, state=state)
    world.served_at(T0 + 60)
    assert (world.open(), world.items(*SEATS)) == (2, 2)
    world.served_at(T0 + 120)
    assert (world.open(), world.items(*SEATS)) == (2, 4)


@pytest.mark.feature("seat-crons-swarm-document")
def test_a_swarm_started_while_the_pass_takes_the_lock_keeps_its_crons(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    taken = seat_crons.held
    started: list[str] = []

    @contextmanager
    def starting(*args: Any) -> Iterator[lease.Lease]:
        with taken(*args) as lock:
            world.store.update(SLUG, state="running")
            started.append(SLUG)
            yield lock

    monkeypatch.setattr(seat_crons, "held", starting)
    world.store.update(SLUG, state="stopped")
    world.served_at(T0 + 1)
    assert (started, world.open()) == ([SLUG], 2)


@pytest.mark.feature("seat-crons-swarm-document")
def test_a_cron_removed_by_hand_at_the_same_moment_never_ends_the_pass(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    refused: list[str] = []

    def removed(on: Scheduler, kind: str, entry_id: str) -> None:
        refused.append(entry_id)
        raise commands.CommandError(f"no open {kind} {entry_id}")

    world.store.update(SLUG, state="stopped")
    with monkeypatch.context() as race:
        race.setattr(commands, "cancel", removed)
        world.served_at(T0 + 60)
    assert (len(refused), world.items(*SEATS), world.items(OTHER_SEAT)) == (1, 0, 1)
    world.served_at(T0 + 61)
    assert world.open() == 0


@pytest.mark.feature("seat-crons-swarm-document")
def test_a_served_swarm_the_store_no_longer_holds_never_ends_the_pass(world: World) -> None:
    world.serves("gone")
    world.served_at(T0 + 60)
    assert world.items(*SEATS, OTHER_SEAT) == 3


@pytest.mark.feature("seat-crons-swarm-document")
@pytest.mark.parametrize("ended", [seat_crons.ENDED, (), (*seat_crons.ENDED, "running")])
def test_the_registered_check_fails_once_a_stop_leaves_crons_or_a_live_swarm_loses_them(
    monkeypatch: pytest.MonkeyPatch, ended: tuple[str, ...]
) -> None:
    right = ended == seat_crons.ENDED
    monkeypatch.setattr(seat_crons, "ENDED", ended)
    assert fresh_proof.CHECKS["seat-crons-end-with-swarm"] is seat_crons_after_stop.cancelled
    assert seat_crons_after_stop.cancelled() is right
