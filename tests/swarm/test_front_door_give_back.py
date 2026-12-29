"""The front door takes its duties back once its home hive beats again and a master of its own works there."""

import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.hive import front_beat, reports
from scripts.inbox.store import InboxStore, Item
from scripts.swarm import idle, master_move, progress_email, seat_fence, tick
from scripts.swarm.store import MASTER, SLAVE, RedisStore
from scripts.swarm_v2 import lease_file, masters, stand_in
from scripts.tick import registry
from scripts.tick.steps import masters as master_steps
from tests.swarm.test_master_hive_failover import NOW, hive, seated
from tests.swarm.test_tick import FakeRuntime, store  # noqa: F401

pytestmark = pytest.mark.unit

FRONT, SECOND, HOME_SLAVE, SECOND_SLAVE = "master@sw", "master-2@sw", "slave@sw", "slave-2@sw"
LAUNCHED, SILENCE, BEAT, MINUTE = NOW - 7_200_000, 900_000, 15_000, 60_000


class World:
    """The swarm with its front door on hive root, silent since NOW, and master two standing in on hive spare."""

    def __init__(self, swarm: RedisStore, now: SimpleNamespace) -> None:
        self.store, self.now, self.runtime = swarm, now, FakeRuntime()
        masters.MasterSeats(swarm.redis).set_count("sw", 2)
        times: dict[str, Any] = {"started_at": LAUNCHED, "launched_at": LAUNCHED}
        self.front = seated(swarm, on="root", **times)
        self.second = seated(swarm, "master-2", on="spare", **times)
        seated(swarm, "slave", on="root", lane=SLAVE, **times)
        beside = seated(swarm, "slave-2", on="spare", lane=SLAVE, **times)
        for agent in (self.front, self.second):
            idle.beat(swarm.redis, "sw", agent.name, idle.WORKING, NOW - 1)
        self.runtime.live |= {self.second.name, beside.name}
        hive(swarm, "root", NOW)
        front_beat.renew(swarm.redis, "root")
        to = stand_in.Candidate(SECOND, "spare")
        assert stand_in.open_record(swarm.redis, "sw", 0, to, "root", "hive root is silent", NOW)
        self.item = InboxStore(swarm.redis, keep_seat=True).send("operator", FRONT, "how far along")
        stand_in.take_mail(swarm, "sw")
        self.after(SILENCE)

    def after(self, ms: int) -> None:
        self.now.ms += ms
        hive(self.store, "spare", self.now.ms)

    def beat(self, *names: str, started_at: int = LAUNCHED - 1) -> None:
        """One beat of hive root, which reports the sessions it runs."""
        self.after(BEAT)
        hive(self.store, "root", self.now.ms)
        runs = {"generation": self.front.generation, "reported": self.front.name in names}
        report = {"names": [*names], "panes": {}, "observed_at": self.now.ms, "started_at": started_at}
        self.report({**report, "executions": {self.front.execution_id: runs}})
        self.runtime.live |= {*names}
        front_beat.renew(self.store.redis, "root")

    def report(self, report: dict[str, Any]) -> None:
        self.store.redis.set(reports.key("root"), json.dumps(report))

    def idle_day(self) -> None:
        """A whole day with no activity of the front door, after which the store holds no sign of life of it."""
        self.after(idle.BEAT_TTL_S * 1000)
        self.store.redis.delete(idle.key("sw", "heartbeat", self.front.name))

    def back(self) -> None:
        for _ in range(2):
            self.beat(self.front.name)

    def run(self) -> list[str]:
        """One pass of the step; who acts is asked of the record and of the lease file of hive root."""
        box: dict[str, Any] = {"config": self.store.config("sw")}
        state = {"slug": "sw", "store": self.store, "ledger": None, "runtime": self.runtime, "now_ms": self.now.ms}
        steps: dict[str, Any] = {step.name: step for step in registry.steps()}
        said = steps["front door give back"].call(tick, {**state, "box": box}.__getitem__)
        self.one_acts()
        return [*said, *([str(box["raised"])] if "raised" in box else [])]

    def one_acts(self) -> None:
        seats = [FRONT, SECOND, "master-3@sw"]
        assert len([seat for seat in seats if stand_in.acts(self.store.redis, "sw", seat)]) == 1
        assert not (self.acting() == SECOND and stand_in.may_act_here("sw").may)

    def acting(self) -> str:
        return stand_in.acting_seat(self.store.redis, "sw")

    def record(self) -> stand_in.StandIn:
        return stand_in.current(self.store.redis, "sw")

    def mail(self, seat: str) -> list[Item]:
        return InboxStore(self.store.redis).open_items(seat)

    def notes(self) -> dict[str, list[str]]:
        seats = (FRONT, HOME_SLAVE, SECOND, SECOND_SLAVE, "operator")
        found = {seat: [item.text for item in self.mail(seat) if item.ref.startswith(stand_in.NOTE)] for seat in seats}
        return {seat: texts for seat, texts in found.items() if texts}


@pytest.fixture
def world(store: RedisStore, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> World:  # noqa: F811
    now = SimpleNamespace(ms=NOW)
    clock = SimpleNamespace(time=lambda: now.ms / 1000)
    monkeypatch.setattr(stand_in, "time", clock)
    monkeypatch.setattr(lease_file, "clock", lambda: now.ms / 1000)
    monkeypatch.setattr(lease_file, "boot", lambda: "boot")
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr("scripts.swarm.commands.hive_id", lambda: "spare")
    monkeypatch.setattr("scripts.swarm.hook_redis.client", lambda: store.redis)
    return World(store, now)


@pytest.mark.feature("front-door-give-back")
def test_a_session_that_was_only_cut_off_gets_its_duties_back_as_it_is(world: World) -> None:
    assert world.run() == []
    world.back()
    assert world.run()
    assert (world.acting(), world.record().state) == (FRONT, "")
    assert [item.id for item in world.mail(FRONT) if not item.ref.startswith(stand_in.NOTE)] == [world.item.id]
    assert not seat_fence.replaced(world.store.redis, "sw", world.front.name)
    assert world.store.redis.hlen(master_move.fenced("root")) == 0
    assert (world.runtime.killed, world.runtime.masters) == ([], [])
    assert {agent.name: agent.state for agent in world.store.agents("sw")}[world.front.name] == "working"
    world.beat(world.front.name)
    assert stand_in.may_act_here("sw").may
    assert stand_in.leased_by(world.store.redis, "sw") == "root"
    assert world.run() == []


@pytest.mark.feature("front-door-give-back")
def test_each_master_gets_one_note_and_the_operator_none(world: World) -> None:
    inbox = InboxStore(world.store.redis)
    answered = inbox.send("operator", FRONT, "is it up")
    inbox.close(answered.id, world.second.name, "done", "answered")
    settings: dict[str, Any] = {"enabled": True, "cadence_hours": 4}
    home = Path.home()
    progress_email.change(world.store, "repo", home, lambda kept: progress_email.settings(kept, settings, 0))
    left: dict[str, Any] = {"left": 1, "commits": [], "digest": "d1", "message_id": "m1"}

    def leave(kept: progress_email.Record) -> None:
        kept["history"]["pending"] = {**left, "review": None}
        progress_email.sent(kept, left, NOW / 1000 + 60)

    progress_email.change(world.store, "repo", home, leave)
    world.back()
    world.run()
    world.run()
    notes = world.notes()
    assert {seat: len(texts) for seat, texts in notes.items()} == {FRONT: 1, SECOND: 1}
    assert notes[SECOND][0].startswith("master@sw has its duties back")
    told = notes[FRONT][0]
    for words in (
        "master-2@sw acted as front door from 1970-01-01 02:46 UTC to 1970-01-01 03:02 UTC",
        "hive root is silent",
        "last progress email went out at 1970-01-01 02:47 UTC",
        "1 line of the operator answered",
        "1 item is still open",
    ):
        assert words in told


@pytest.mark.feature("front-door-give-back")
def test_with_no_progress_email_in_that_time_the_note_says_so(world: World) -> None:
    world.back()
    world.run()
    assert "no progress email went out" in world.notes()[FRONT][0]


@pytest.mark.feature("front-door-give-back")
def test_a_front_door_that_died_with_its_machine_starts_again_at_home_and_master_two_acts_until_it_reports(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    for _ in range(2):
        world.beat(started_at=world.now.ms)
    assert world.run()
    assert {agent.name: agent.state for agent in world.store.agents("sw")}[world.front.name] == "finished"
    assert world.acting() == SECOND
    silent_s = (world.now.ms - NOW) // 1000 + world.store.config("sw").master_move_grace
    lost = f"the hive root that ran {world.front.name} stopped its heartbeat {silent_s} seconds ago"
    assert lost in world.store.handoff("sw", MASTER)
    assert world.store.redis.hlen(master_move.fenced("root")) == 0
    assert world.run() == []

    monkeypatch.setattr("scripts.swarm.commands.hive_id", lambda: "root")
    config = world.store.config("sw")
    assert master_steps._master("sw", config, world.store, world.runtime, world.now.ms)
    [(name, task)] = world.runtime.masters
    assert "stopped its heartbeat" in task["handoff"]
    assert task["hive"] == "root"
    world.beat(name)
    assert world.run() == []
    assert world.acting() == SECOND

    started = next(agent for agent in world.store.agents("sw") if agent.name == name)
    placed = replace(started, hive="root", runtime_target={"host_id": "root"}, state="working")
    world.store.start_execution("sw", placed, world.front.execution_id)
    idle.beat(world.store.redis, "sw", name, idle.WORKING, world.now.ms)
    assert world.run()
    assert world.acting() == FRONT


@pytest.mark.feature("front-door-give-back")
def test_a_session_its_hive_has_not_named_for_long_enough_is_not_ended(world: World) -> None:
    world.front = replace(world.front, launched_at=world.now.ms)
    world.store.put_agent("sw", world.front)
    for _ in range(2):
        world.beat(started_at=world.now.ms + 1)
    assert world.run() == []
    assert world.store.handoff("sw", MASTER) == ""


@pytest.mark.feature("front-door-give-back")
def test_a_session_whose_hooks_never_reported_since_its_start_does_not_get_the_duties(world: World) -> None:
    world.store.redis.delete(idle.key("sw", "heartbeat", world.front.name))
    world.back()
    assert world.run() == []
    assert world.acting() == SECOND


@pytest.mark.feature("front-door-give-back")
def test_a_session_idle_for_a_day_gets_its_duties_back_once_its_own_hive_reports_it_running(world: World) -> None:
    world.idle_day()
    assert world.run() == []
    world.back()
    assert world.run()
    assert (world.acting(), world.record().state) == (FRONT, "")
    assert {seat: len(texts) for seat, texts in world.notes().items()} == {FRONT: 1, SECOND: 1}


@pytest.mark.feature("front-door-give-back")
@pytest.mark.parametrize("beats", [0, 2])
def test_a_session_idle_for_a_day_on_a_silent_hive_does_not_get_the_duties(world: World, beats: int) -> None:
    world.idle_day()
    world.runtime.live.add(world.front.name)
    for _ in range(beats):
        world.beat(world.front.name)
    world.after(5 * MINUTE)
    assert world.run() == []
    assert (world.acting(), world.record().state) == (SECOND, stand_in.ACTING)


@pytest.mark.feature("front-door-give-back")
@pytest.mark.parametrize("row", [None, {"reported": False}, {"generation": -1}])
def test_a_session_idle_for_a_day_that_its_hive_does_not_report_running_does_not_get_the_duties(
    world: World, row: dict[str, Any] | None
) -> None:
    world.idle_day()
    world.back()
    report = reports.Reports(world.store.redis).read("root")
    assert report is not None
    runs = report["executions"][world.front.execution_id]
    world.report({**report, "executions": {} if row is None else {world.front.execution_id: {**runs, **row}}})
    assert world.run() == []
    assert (world.acting(), world.record().state) == (SECOND, stand_in.ACTING)


@pytest.mark.feature("front-door-give-back")
def test_the_return_waits_while_the_operator_talks_to_master_two(world: World) -> None:
    world.back()
    idle.prompted(world.store.redis, "sw", world.second.name, world.now.ms)
    idle.answered(world.store.redis, "sw", world.second.name, world.now.ms)
    for _ in range(4):
        assert world.run() == []
        assert (world.acting(), world.record().state) == (SECOND, stand_in.ACTING)
        world.after(MINUTE)
        world.beat(world.front.name)
    world.after(MINUTE)
    world.beat(world.front.name)
    assert world.run()
    assert world.acting() == FRONT


@pytest.mark.feature("front-door-give-back")
@pytest.mark.parametrize("cut", ["mark_returning", "return_mail", "close_record"])
def test_a_pass_cut_after_any_step_is_finished_by_the_next(
    world: World, monkeypatch: pytest.MonkeyPatch, cut: str
) -> None:
    world.back()
    real = getattr(stand_in, cut)

    def dies(*args: Any) -> Any:
        real(*args)
        world.one_acts()
        raise RuntimeError(f"cut after {cut}")

    with monkeypatch.context() as broken:
        broken.setattr(stand_in, cut, dies)
        assert world.run() == [f"cut after {cut}"]
    late = InboxStore(world.store.redis).send("operator", FRONT, "sent between the passes")
    world.run()
    assert (world.acting(), world.record().state) == (FRONT, "")
    kept = {item.id for item in world.mail(FRONT) if not item.ref.startswith(stand_in.NOTE)}
    assert kept == {world.item.id, late.id}
    assert {seat: len(texts) for seat, texts in world.notes().items()} == {FRONT: 1, SECOND: 1}


@pytest.mark.feature("front-door-give-back")
def test_a_pass_cut_between_the_two_notes_sends_neither_twice(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    world.back()
    real, sent = InboxStore.send, list[str]()

    def once(self: InboxStore, *args: Any, **kwargs: Any) -> Item:
        if sent:
            raise RuntimeError("cut between the notes")
        sent.append("one")
        return real(self, *args, **kwargs)

    with monkeypatch.context() as broken:
        broken.setattr(InboxStore, "send", once)
        assert world.run() == ["cut between the notes"]
    assert world.acting() == FRONT
    world.run()
    world.run()
    assert {seat: len(texts) for seat, texts in world.notes().items()} == {FRONT: 1, SECOND: 1}


@pytest.mark.feature("front-door-give-back")
def test_a_hive_that_beats_once_and_goes_silent_leaves_master_two_acting(world: World) -> None:
    world.beat(world.front.name)
    assert world.run() == []
    for _ in range(6):
        world.after(MINUTE)
        assert world.run() == []
    assert (world.acting(), world.record().state, world.record().epoch) == (SECOND, stand_in.ACTING, 1)


@pytest.mark.feature("front-door-give-back")
@pytest.mark.parametrize("why", ["silent", "typed"])
def test_a_return_that_can_no_longer_end_leaves_master_two_acting_with_its_mail(world: World, why: str) -> None:
    world.back()
    assert stand_in.mark_returning(world.store.redis, "sw", 1)
    assert stand_in.return_mail(world.store, "sw") == [world.item.id]
    if why == "silent":
        world.after(5 * MINUTE)
    else:
        idle.prompted(world.store.redis, "sw", world.second.name, world.now.ms)
    assert world.run()
    record = world.record()
    assert (record.seat, record.hive, record.state, record.opened_at) == (SECOND, "spare", stand_in.ACTING, NOW)
    assert stand_in.take_mail(world.store, "sw") == [world.item.id]
    assert world.notes() == {}


@pytest.mark.feature("front-door-give-back")
def test_a_progress_email_in_flight_holds_the_close(world: World) -> None:
    due: dict[str, Any] = {"enabled": True, "cadence_hours": 4}
    change = progress_email.change
    change(world.store, "repo", Path.home(), lambda kept: progress_email.settings(kept, due, 0))
    world.back()
    at = world.now.ms / 1000
    assert change(world.store, "repo", Path.home(), lambda kept: progress_email.lock(kept, "slave two", at))
    world.run()
    assert (world.acting(), world.record().state) == (SECOND, stand_in.RETURNING)
    change(world.store, "repo", Path.home(), lambda kept: progress_email.unlock(kept, "slave two"))
    world.run()
    assert world.acting() == FRONT


@pytest.mark.feature("front-door-give-back")
def test_a_record_the_operator_ended_sends_no_note(world: World) -> None:
    stand_in.end(world.store.redis, "sw", world.now.ms)
    world.back()
    assert world.run() == []
    assert world.notes() == {}


@pytest.mark.feature("front-door-give-back")
def test_with_no_record_ever_open_the_step_does_nothing(store: RedisStore) -> None:  # noqa: F811
    runtime = SimpleNamespace(live_names=lambda: pytest.fail("the live sessions were read"))
    assert stand_in.give_back("sw", store.config("sw"), store, runtime, NOW) == []
    assert stand_in.current(store.redis, "sw") == stand_in.StandIn()


@pytest.mark.feature("front-door-give-back")
def test_the_live_check_plays_the_return_and_fails_once_one_beat_is_enough_or_an_idle_day_holds_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.feature_checks import front_door_give_back

    assert front_door_give_back.main() == 0
    with monkeypatch.context() as broken:
        broken.setattr(stand_in, "_home_beats", lambda *_: True)
        assert front_door_give_back.main() == 1
    monkeypatch.setattr(stand_in, "_runs_at_home", lambda *_: False)
    assert front_door_give_back.main() == 1
