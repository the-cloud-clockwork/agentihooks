"""A one shot timer aimed at a seat moves into the swarm's seat cron document, so it outlives the computer it was made
on and reaches its seat once, whichever scheduler lives; a timer aimed at a session stays on its computer."""

import json
from typing import Any

import pytest

from scripts.events.redis_state import RedisStateStore
from scripts.feature_checks import seat_timer_moves
from scripts.inbox.store import InboxStore
from scripts.scheduler import cli, commands
from scripts.scheduler.core import ABANDONED_S, Entry, Scheduler
from scripts.scheduler.slots import InboxSlot
from scripts.storage.errors import NotPermitted
from scripts.swarm import fresh_proof, seat_crons
from scripts.swarm.store import RedisStore, SwarmConfig

pytestmark = pytest.mark.unit

SLUG = "sw"
SEAT = "master@sw"
SLAVE = "slave@sw"
SESSION = "sid-1"
OWNER = "master@323133-1602"
TEXT = "look at the release"
T0 = 1_800_000_000.0
DUE = T0 + 300


class Killed(BaseException):
    """The host's process ends here, with none of its handlers run."""


class World:
    """One swarm store and the hosts that share it."""

    def __init__(self) -> None:
        from tests.store_double import StoreDouble

        self.redis: Any = StoreDouble()
        self.store = RedisStore(self.redis)
        self.store.create(SwarmConfig(SLUG, "/repo", 2, 1))

    def host(self, machine: str) -> Scheduler:
        """A host's own scheduler, which holds the swarm among those it backs up."""
        made = Scheduler(RedisStateStore(self.redis, "scheduler"), machine=machine)
        made.change(lambda kept: kept.setdefault(seat_crons.SERVED, {}).update({SLUG: True}))
        return made

    def tick(self, now: float) -> None:
        seat_crons.fire(self.store, SLUG, now)

    def texts(self, address: str = SEAT) -> list[str]:
        return [item.text for item in InboxStore(self.redis).inbox(address)]


@pytest.fixture
def world() -> World:
    return World()


def _timer(on: Scheduler, address: str = SEAT, at: float = DUE) -> str:
    return commands.add_timer(on, OWNER, InboxSlot(address), TEXT, at=at, now=T0)["id"]


def _pass(host: Scheduler, now: float) -> None:
    """One pass of a host's runner."""
    seat_crons.serve(host, now=now)
    host.run_due(now=now)


def _killed_in(step: str, host: Scheduler, monkeypatch: pytest.MonkeyPatch) -> None:
    """The host dies in the named write of the move, before the store took it."""

    def die(*args: object) -> None:
        raise Killed

    with monkeypatch.context() as fault:
        fault.setattr(seat_crons, step, die)
        with pytest.raises(Killed):
            _pass(host, T0)


@pytest.mark.feature("seat-crons-swarm-document")
@pytest.mark.parametrize("address", [SEAT, SLAVE])
@pytest.mark.parametrize("survivors", ["tick", "host", "both"])
def test_a_seat_timer_whose_first_host_is_gone_reaches_its_seat_once(
    world: World, address: str, survivors: str
) -> None:
    lost, hive = world.host("workstation"), world.host("hive")
    _timer(lost, address)
    _pass(lost, T0)

    seen: list[list[str]] = []
    for now in (DUE - 1, DUE, DUE + 1, DUE + ABANDONED_S + 1, DUE + 2 * ABANDONED_S):
        if survivors != "host":
            world.tick(now)
        if survivors != "tick":
            _pass(hive, now)
        seen.append(world.texts(address))

    assert seen == [[], *[[TEXT]] * 4]


@pytest.mark.feature("seat-crons-swarm-document")
def test_a_seat_timer_claimed_before_its_host_died_keeps_its_receipt(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = world.host("workstation")
    made = _timer(host)

    def down(slot: InboxSlot, event: dict[str, Any], delivery_id: str, state: Any) -> None:
        raise OSError("inbox down")

    with monkeypatch.context() as fault:
        fault.setattr(InboxSlot, "deliver", down)
        host.run_due(now=DUE)
    claimed = host.get(made).record["pending"]

    seat_crons.serve(host, now=T0)
    world.tick(DUE + 1)

    assert [item.id for item in InboxStore(world.redis).inbox(SEAT)] == [f"{claimed['id']}:{claimed['slots'][0]['id']}"]
    assert host.records() == []


@pytest.mark.feature("seat-crons-swarm-document")
def test_two_seat_timers_with_one_text_both_arrive(world: World) -> None:
    host = world.host("workstation")
    _timer(host, at=DUE)
    _timer(host, at=DUE + 60)
    _pass(host, T0)

    world.tick(DUE)
    assert world.texts() == [TEXT]
    world.tick(DUE + 60)
    assert world.texts() == [TEXT, TEXT]


@pytest.mark.feature("seat-crons-swarm-document")
@pytest.mark.parametrize("step", ["_insert", "_dropped"])
def test_a_move_cut_by_a_dead_host_fires_the_timer_once_when_the_host_returns(
    world: World, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    host = world.host("workstation")
    _timer(host)
    _killed_in(step, host, monkeypatch)
    world.tick(DUE)
    world.tick(DUE + ABANDONED_S + 1)

    for later in (DUE + ABANDONED_S + 2, DUE + ABANDONED_S + 3):
        _pass(host, later)
        world.tick(later)

    assert world.texts() == [TEXT]
    assert host.records() == []


@pytest.mark.feature("seat-crons-swarm-document")
def test_a_refused_store_never_revives_a_timer_an_earlier_pass_already_copied(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = world.host("workstation")
    _timer(host)
    _killed_in("_dropped", host, monkeypatch)

    def refuse(self: Scheduler, change: Any, *, lease: Any = None) -> None:
        raise NotPermitted("read only")

    swarm = type("Refusing", (Scheduler,), {"change": refuse})
    with monkeypatch.context() as fault:
        fault.setattr(
            seat_crons,
            "document",
            lambda store, slug: swarm(
                RedisStateStore(world.redis, "scheduler"), namespace=store.key(slug, "seat-crons")
            ),
        )
        with pytest.raises(NotPermitted):
            seat_crons.serve(host, now=T0)
    host.run_due(now=DUE)
    world.tick(DUE)
    _pass(host, DUE + 1)

    assert world.texts() == [TEXT]


@pytest.mark.feature("seat-crons-swarm-document")
def test_a_seat_timer_cancelled_while_its_host_moves_it_never_fires(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    host = world.host("workstation")
    made = _timer(host)
    opened = getattr(commands, "_open")

    def moved(on: Scheduler, kind: str, entry_id: str) -> Entry:
        found = opened(on, kind, entry_id)
        seat_crons.serve(host, now=T0)
        return found

    monkeypatch.setattr(commands, "connect", lambda: host)
    monkeypatch.setattr(commands, "_open", moved)
    assert cli.timer(["cancel", made]) == 0
    assert json.loads(capsys.readouterr().out)["state"] == "cancelled"

    _pass(host, DUE)
    world.tick(DUE)
    assert world.texts() == []


@pytest.mark.feature("seat-crons-swarm-document")
def test_a_session_timer_stays_on_its_host_and_fires_there(world: World) -> None:
    host = world.host("workstation")
    made = _timer(host, SESSION)
    _timer(host)
    seat_crons.serve(host, now=T0)
    assert made in [row["id"] for row in host.records()]
    assert made not in [row["id"] for row in seat_crons.document(world.store, SLUG).records()]

    world.tick(DUE)
    assert world.texts(SESSION) == []
    _pass(host, DUE)
    assert world.texts(SESSION) == [TEXT]


@pytest.mark.feature("seat-crons-swarm-document")
@pytest.mark.parametrize("broken", ["", "stays", "folds"])
def test_the_registered_check_fails_once_a_seat_timer_stays_or_folds(
    monkeypatch: pytest.MonkeyPatch, broken: str
) -> None:
    insert = getattr(seat_crons, "_insert")

    def folding(row: dict[str, Any], kept: dict[str, Any]) -> None:
        if not kept["entries"]:
            insert(row, kept)

    def staying(row: dict[str, Any]) -> str:
        return ""

    if broken == "stays":
        monkeypatch.setattr(seat_crons, "_seat_slug", staying)
    if broken == "folds":
        monkeypatch.setattr(seat_crons, "_insert", folding)

    assert fresh_proof.CHECKS["seat-timer-moves"] is seat_timer_moves.moved
    assert seat_timer_moves.moved() is not bool(broken)
