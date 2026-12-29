"""A schedule aimed at a quick swarm seat reaches its room and its idle pane, never a mailbox no quick session reads."""

import os
from pathlib import Path

import pytest

from scripts.events.redis_state import RedisStateStore
from scripts.herdr_host import HerdrError
from scripts.quick import completion, launch, member, registry, room, tick
from scripts.scheduler import commands
from scripts.scheduler.core import Scheduler
from scripts.scheduler.slots import InboxSlot, QuickSlot, restore
from tests.quick import live_swarm
from tests.store_double import StoreDouble

pytestmark = pytest.mark.unit

OWNER = f"{live_swarm.QUICK_ID}-eng-1"
SOCKET = "/run/herdr.sock"


class Panes:
    """A herdr whose panes hold an idle agent, or a working one, and that keeps what was prompted."""

    def __init__(self, status: str = "idle") -> None:
        self.state = status
        self.text = ""
        self.sockets: list[str | None] = []
        self.prompts: list[tuple[str, str]] = []

    def __call__(self, environ: dict[str, str]) -> "Panes":
        self.sockets.append(environ.get("HERDR_SOCKET_PATH"))
        return self

    def status(self, pane_id: str) -> str:
        return self.state

    def typed(self, pane_id: str) -> str:
        return self.text

    def screen(self, pane_id: str) -> str:
        return ""

    def bare(self, pane_id: str) -> bool | None:
        return False

    def prompt(self, pane_id: str, text: str) -> bool:
        self.prompts.append((pane_id, text))
        return True


@pytest.fixture
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("HERDR_SOCKET_PATH", SOCKET)
    quick = tmp_path / "quick"
    live_swarm.up(quick, os.environ)
    return quick


@pytest.fixture
def panes(monkeypatch: pytest.MonkeyPatch) -> Panes:
    live = Panes()
    monkeypatch.setattr(tick, "LiveHerdr", live)
    return live


@pytest.fixture
def scheduler() -> Scheduler:
    return Scheduler(RedisStateStore(StoreDouble(), "scheduler"), machine="proof")


def _armed(scheduler: Scheduler, address: str) -> None:
    slot = commands.target_slot("seat", address)
    on = commands.seat_home(scheduler, slot)
    assert on is scheduler
    commands.add_cron(on, OWNER, slot, "check in", expression="* * * * *", now=100)


@pytest.mark.parametrize(
    ("address", "seat"), [(live_swarm.MASTER, "master"), (live_swarm.WORKER, "eng-1")], ids=["master", "worker"]
)
@pytest.mark.feature("session-cron-block")
def test_the_address_of_a_live_quick_seat_names_its_room_and_survives_the_store(
    folder: Path, address: str, seat: str
) -> None:
    slot = commands.target_slot("seat", address)
    assert slot == QuickSlot(str(folder), seat, SOCKET)
    assert restore(slot.record()) == slot


@pytest.mark.parametrize("address", [f"eng-9@{live_swarm.QUICK_ID}", "master@quick-00000000"], ids=["seat", "swarm"])
@pytest.mark.feature("session-cron-block")
def test_a_quick_address_that_names_no_live_seat_is_refused(folder: Path, address: str) -> None:
    with pytest.raises(commands.CommandError) as refused:
        commands.target_slot("seat", address)
    assert str(refused.value) == f"{address} is no seat of a live quick swarm on this host"


@pytest.mark.feature("session-cron-block")
def test_a_seat_of_a_ledger_swarm_keeps_its_inbox(folder: Path) -> None:
    assert commands.target_slot("seat", "master@quick-fixes") == InboxSlot("master@quick-fixes")


@pytest.mark.parametrize(
    ("address", "seat", "pane"),
    [(live_swarm.MASTER, "master", live_swarm.MASTER_PANE), (live_swarm.WORKER, "eng-1", live_swarm.WORKER_PANE)],
    ids=["master", "worker"],
)
@pytest.mark.feature("session-cron-block")
def test_a_due_seat_cron_posts_its_text_and_wakes_the_idle_pane_at_every_firing(
    scheduler: Scheduler, folder: Path, panes: Panes, address: str, seat: str, pane: str
) -> None:
    _armed(scheduler, address)
    assert scheduler.run_due(now=120) == 1
    assert room.unread(folder, seat) == [{"at": 120, "from": OWNER, "to": seat, "text": "check in", "fired": True}]
    assert scheduler.run_due(now=180) == 1
    assert [line["at"] for line in room.unread(folder, seat)] == [180]
    assert panes.prompts == [(pane, tick.ROOM.format(count=1))] * 2
    assert set(panes.sockets) == {SOCKET}


@pytest.mark.feature("session-cron-block")
def test_a_busy_seat_keeps_the_line_in_its_room_and_its_pane_is_not_typed_into(
    scheduler: Scheduler, folder: Path, panes: Panes
) -> None:
    panes.state = "working"
    _armed(scheduler, live_swarm.WORKER)
    scheduler.run_due(now=120)
    assert (room.waiting(folder, "eng-1"), panes.prompts) == (1, [])


@pytest.mark.feature("session-cron-block")
def test_a_wake_herdr_does_not_answer_is_logged_and_the_line_waits_in_the_room(
    scheduler: Scheduler,
    folder: Path,
    panes: Panes,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(panes, "bare", lambda pane_id: None)
    _armed(scheduler, live_swarm.WORKER)
    scheduler.run_due(now=120)
    assert (room.waiting(folder, "eng-1"), panes.prompts) == (1, [])
    assert f"herdr does not answer for eng-1 of {folder}" in caplog.text


@pytest.mark.feature("session-cron-block")
def test_a_wake_that_fails_half_way_keeps_one_line_and_the_cron_goes_on(
    scheduler: Scheduler, folder: Path, panes: Panes, monkeypatch: pytest.MonkeyPatch
) -> None:
    def lost(pane_id: str) -> str:
        raise HerdrError("herdr pane read: no such pane")

    _armed(scheduler, live_swarm.WORKER)
    with monkeypatch.context() as broken:
        broken.setattr(panes, "typed", lost)
        scheduler.run_due(now=120)
    scheduler.run_due(now=121)
    assert room.waiting(folder, "eng-1") == 1
    assert scheduler.run_due(now=180) == 1
    assert room.waiting(folder, "eng-1") == 2


@pytest.mark.feature("session-cron-block")
def test_one_firing_delivered_twice_posts_one_line(folder: Path, panes: Panes) -> None:
    state = RedisStateStore(StoreDouble(), "scheduler")
    event = {"owner": OWNER, "payload": "check in", "fired_at": 120.5}
    for _ in range(2):
        QuickSlot(str(folder), "eng-1").deliver(event, "firing-1", state)
    assert room.waiting(folder, "eng-1") == 1


@pytest.mark.feature("session-cron-block")
def test_a_firing_after_the_quick_swarm_stopped_writes_nothing(
    scheduler: Scheduler, folder: Path, panes: Panes
) -> None:
    _armed(scheduler, live_swarm.MASTER)
    live_swarm.stop(folder, os.environ)
    before = (folder / "room" / "chat.jsonl").exists()
    assert scheduler.run_due(now=120) == 1
    assert (before, (folder / "room" / "chat.jsonl").exists(), panes.prompts) == (False, False, [])


def _handed_off(folder: Path, seat: str) -> member.Member:
    registry.set_state(folder, seat, registry.PENDING)
    found = member.find({member.DIR_ENV: str(folder), member.SEAT_ENV: seat})
    assert found is not None
    return found


def _never(folder: Path, seat: str) -> str:
    raise AssertionError(f"{seat} was started again")


@pytest.mark.parametrize(("state", "text"), [("working", ""), ("idle", "not sent yet")], ids=["working", "unsent"])
@pytest.mark.feature("session-cron-block")
def test_a_cron_a_handed_off_master_missed_wakes_it_once_its_old_session_can_answer(
    scheduler: Scheduler, folder: Path, panes: Panes, monkeypatch: pytest.MonkeyPatch, state: str, text: str
) -> None:
    monkeypatch.setattr(completion, "start", lambda *_: "waiting")

    def outcome() -> str:
        return tick.checks(os.environ, panes, 200.0)[0]["outcome"]

    _handed_off(folder, "master")
    _armed(scheduler, live_swarm.MASTER)
    panes.state, panes.text = state, text
    scheduler.run_due(now=120)
    outcome()
    assert panes.prompts == []
    panes.state, panes.text = "idle", ""
    assert outcome() == "room"
    room.post(folder, "eng-1", "master", "stage done", 201)
    assert outcome() == registry.PENDING
    assert panes.prompts == [(live_swarm.MASTER_PANE, tick.ROOM.format(count=1))]


@pytest.mark.feature("session-cron-block")
def test_the_hourly_round_wakes_a_handed_off_worker_for_a_cron_and_for_no_other_line(
    scheduler: Scheduler, folder: Path, panes: Panes
) -> None:
    def outcome() -> str:
        rows = tick.round_for(folder, panes, _never, 200.0, _never)
        return next(row["outcome"] for row in rows if row["seat"] == "eng-1")

    _handed_off(folder, "eng-1")
    room.post(folder, "master", "eng-1", "go on", 100)
    assert outcome() == "occupied"
    _armed(scheduler, live_swarm.WORKER)
    panes.state = "working"
    scheduler.run_due(now=120)
    panes.state = "idle"
    assert [outcome(), outcome()] == ["room", "occupied"]
    assert panes.prompts == [(live_swarm.WORKER_PANE, tick.ROOM.format(count=2))]


@pytest.mark.parametrize("seat", ["master", "eng-1"])
@pytest.mark.feature("session-cron-block")
def test_the_successor_opens_with_the_crons_nobody_read(
    scheduler: Scheduler, folder: Path, panes: Panes, seat: str
) -> None:
    panes.state = "working"
    _armed(scheduler, f"{seat}@{live_swarm.QUICK_ID}")
    ready = member.find({member.DIR_ENV: str(folder), member.SEAT_ENV: seat})
    assert ready is not None
    room.post(folder, "eng-2", seat, "stage done", 100)
    scheduler.run_due(now=120)
    scheduler.run_due(now=180)
    assert "check in" not in launch.opening(ready)
    found = _handed_off(folder, seat)
    opening = launch.opening(found)
    assert opening.count("- fired 2 times, last 1970-01-01 00:03 UTC: check in") == opening.count("check in") == 1
    assert "stage done" not in opening and room.waiting(folder, seat) == 3
    room.unread(folder, seat)
    assert "check in" not in launch.opening(found)
