"""Master two takes the front door's duties when the workstation is gone and gives them back, on a moving clock. After
every pass at most one master seat may act, and nobody is launched."""

import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.hive import front_beat, handoff_order, registry, reports
from scripts.inbox.store import InboxStore, Item
from scripts.scheduler import commands
from scripts.scheduler.slots import InboxSlot
from scripts.swarm import idle, master_move, master_start, progress_email, seat_crons, seat_fence
from scripts.swarm.store import MASTER, SLAVE, AgentRecord, RedisStore
from scripts.swarm.tick import tick
from scripts.swarm_v2 import lease_file, master_scale, masters, stand_in, takeover
from tests.swarm.test_master_hive_failover import LAUNCH, hive, seated
from tests.swarm.test_master_recovery import patient_steps as patient_steps
from tests.swarm.test_tick import FakeRuntime, store, tasks  # noqa: F401

pytestmark = pytest.mark.unit

FRONT, SECOND, THIRD = "master@sw", "master-2@sw", "master-3@sw"
HOME_SLAVE, SECOND_SLAVE = "slave@sw", "slave-2@sw"
SEATS = (FRONT, HOME_SLAVE, SECOND, SECOND_SLAVE, THIRD, "slave-3@sw")
START = 1_800_000_000_000
LAUNCHED, SECOND_MS, MINUTE = START - 7_200_000, 1000, 60_000


class Round:
    """A swarm with its front door on hive root, the workstation, and master two on hive spare."""

    def __init__(self, swarm: RedisStore, now: SimpleNamespace) -> None:
        self.store, self.now, self.runtime = swarm, now, FakeRuntime()
        self.beating, self.on = {"root", "spare"}, dict[str, list[AgentRecord]]()
        swarm.update("sw", master_hives=["root", "spare"])
        masters.MasterSeats(swarm.redis).set_count("sw", 2)
        self.front, self.slave = self.sit("master", "root"), self.sit("slave", "root")
        self.second, self.second_slave = self.sit("master-2", "spare"), self.sit("slave-2", "spare")
        self.beat()

    def sit(self, seat: str, on: str) -> AgentRecord:
        lane = SLAVE if seat.startswith(SLAVE) else MASTER
        agent = seated(self.store, seat, on=on, lane=lane, started_at=LAUNCHED, launched_at=LAUNCHED)
        self.on.setdefault(on, []).append(agent)
        return agent

    def beat(self) -> None:
        """What each beating hive tells the store: its beat, its sessions, their hooks and the front door lease."""
        self.runtime.live = set()
        for name in self.beating:
            hive(self.store, name, self.now.ms)
            names = [agent.name for agent in self.on.get(name, [])]
            report = {"names": names, "panes": {}, "executions": {}, "observed_at": self.now.ms}
            self.store.redis.set(reports.key(name), json.dumps({**report, "started_at": LAUNCHED - 1}))
            self.runtime.live |= {*names}
            for agent in names:
                idle.beat(self.store.redis, "sw", agent, idle.WORKING, self.now.ms)
            front_beat.renew(self.store.redis, name)

    def after(self, ms: int) -> None:
        self.now.ms += ms
        self.beat()

    def lose(self, *names: str) -> None:
        for name in names:
            self.beating.discard(name)
            self.store.redis.delete(reports.key(name))
        self.runtime.live -= {agent.name for name in names for agent in self.on.get(name, [])}

    def run(self) -> list[str]:
        said: list[str] = tick("sw", self.store, tasks(), self.runtime, self.now.ms)
        self.one_acts()
        return said

    def fail_over(self) -> list[str]:
        said = master_move.fail_over("sw", self.store.config("sw"), self.store, self.runtime, self.now.ms)
        self.one_acts()
        return said

    def one_acts(self) -> None:
        acting = [seat for seat in (FRONT, SECOND, THIRD) if stand_in.acts(self.store.redis, "sw", seat)]
        assert len(acting) == 1
        assert not (acting != [FRONT] and stand_in.may_act_here("sw").may)

    def acting(self) -> str:
        return stand_in.acting_seat(self.store.redis, "sw")

    def record(self) -> stand_in.StandIn:
        return stand_in.current(self.store.redis, "sw")

    def states(self) -> dict[str, str]:
        return {agent.name: agent.state for agent in self.store.agents("sw")}

    def open_mail(self, seat: str) -> list[Item]:
        return InboxStore(self.store.redis).open_items(seat)

    def where(self, item_id: str) -> str:
        found = InboxStore(self.store.redis).find(item_id, "test")
        assert found is not None
        return found.address

    def told(self, seat: str) -> list[str]:
        return [item.text for item in self.open_mail(seat) if "act as front door" in item.text]

    def nothing_moved(self) -> None:
        """No fence, no lost handoff, no pending move, no launch; the front door keeps its record."""
        assert (self.runtime.masters, self.runtime.spawned, self.runtime.killed) == ([], [], [])
        assert self.store.redis.hlen(master_move.fenced("root")) == 0
        assert not seat_fence.replaced(self.store.redis, "sw", self.front.name)
        assert self.store.handoff("sw", MASTER) == ""
        assert master_move.pending(self.store, "sw") is None


@pytest.fixture
def play(store: RedisStore, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Round:  # noqa: F811
    now = SimpleNamespace(ms=START)
    monkeypatch.setattr("time.time", lambda: now.ms / 1000)
    monkeypatch.setattr(lease_file, "clock", lambda: now.ms / 1000)
    monkeypatch.setattr(lease_file, "boot", lambda: "boot")
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr("scripts.swarm.commands.hive_id", lambda: "spare")
    monkeypatch.setattr("scripts.swarm.hook_redis.client", lambda: store.redis)
    return Round(store, now)


def gone(play: Round, *names: str) -> None:
    """The named hives are silent past the grace and the tick passed once since."""
    play.lose(*names or ("root",))
    play.after(301 * SECOND_MS)


@pytest.mark.feature("stand-in-takeover")
def test_the_full_round_has_one_acting_seat_at_every_step_and_launches_nobody(play: Round) -> None:
    play.run()
    assert play.acting() == FRONT
    play.lose("root")
    sent = InboxStore(play.store.redis, keep_seat=True).send("operator", FRONT, "how far along")
    play.after(299 * SECOND_MS)
    play.run()
    assert (play.acting(), stand_in.may_act_here("sw").may) == (FRONT, False)
    play.after(2 * SECOND_MS)
    play.run()
    record = play.record()
    assert (record.seat, record.hive, record.home, record.state) == (SECOND, "spare", "root", stand_in.ACTING)
    assert play.where(sent.id) == SECOND
    assert len(play.told(SECOND)) == 1
    play.nothing_moved()

    on = seat_crons.document(play.store, "sw")
    for cron in seat_crons.CRONS:
        owner, seat = (seat_crons.SAFETY_OWNER, FRONT) if cron.master else (seat_crons.OWNER, HOME_SLAVE)
        before = {name: len(play.open_mail(name)) for name in SEATS}
        made = commands.add_cron(
            on, owner, InboxSlot(seat), cron.name, expression=cron.expression, now=play.now.ms / 1000
        )
        seat_crons.fire(play.store, "sw", made["due"] + 1)
        grown = {name for name in SEATS if len(play.open_mail(name)) > before[name]}
        assert grown and not grown & {FRONT, HOME_SLAVE}, cron.name

    for _ in range(12):
        play.after(5 * MINUTE)
        play.run()
        assert play.acting() == SECOND
    assert len(play.told(SECOND)) == 1
    assert (play.runtime.masters, play.runtime.spawned) == ([], [])
    kept = play.states()
    assert [kept.get(agent.name) for agent in (play.front, play.slave)] == ["working", "working"]

    play.beating.add("root")
    for _ in range(4):
        play.after(15 * SECOND_MS)
        play.run()
    assert (play.acting(), play.record().state) == (FRONT, "")
    assert play.where(sent.id) == FRONT
    assert (play.runtime.masters, play.runtime.spawned) == ([], [])
    play.after(15 * SECOND_MS)
    assert stand_in.may_act_here("sw").may


@pytest.mark.feature("stand-in-takeover")
def test_the_progress_email_changes_hands_with_the_duties(play: Round, monkeypatch: pytest.MonkeyPatch) -> None:
    def may(agent: AgentRecord) -> bool:
        for key, value in (("SWARM", "sw"), ("AGENT_NAME", agent.name), ("SWARM_LANE", agent.lane)):
            monkeypatch.setenv(f"AGENTIHOOKS_{key}", value)
        return progress_email.may_send(play.store)

    settings: dict[str, Any] = {"enabled": True, "cadence_hours": 4}
    progress_email.change(play.store, "repo", Path.home(), lambda kept: progress_email.settings(kept, settings, 0))
    assert (may(play.slave), may(play.second_slave)) == (True, False)
    gone(play)
    play.run()
    assert (may(play.slave), may(play.second_slave)) == (False, True)
    at = play.now.ms / 1000
    assert progress_email.change(
        play.store, "repo", Path.home(), lambda kept: progress_email.lock(kept, play.second_slave.name, at)
    )


@pytest.mark.feature("stand-in-takeover")
def test_a_lease_the_store_still_holds_delays_the_takeover(play: Round) -> None:
    gone(play)
    play.store.redis.set(stand_in._lease_key("sw"), "root", ex=60)
    assert play.fail_over() == []
    assert play.acting() == FRONT
    play.nothing_moved()
    play.after(61 * SECOND_MS)
    assert play.fail_over()
    assert play.acting() == SECOND


@pytest.mark.feature("stand-in-takeover")
def test_no_takeover_while_the_operator_talks_to_a_front_door_whose_hooks_report(play: Round) -> None:
    gone(play)
    redis, name = play.store.redis, play.front.name
    for _ in range(3):
        idle.beat(redis, "sw", name, idle.WORKING, play.now.ms)
        idle.prompted(redis, "sw", name, play.now.ms)
        assert play.fail_over() == []
        assert play.acting() == FRONT
        play.nothing_moved()
        play.after(MINUTE)
    play.after(6 * MINUTE)
    assert play.fail_over()
    assert play.acting() == SECOND


@pytest.mark.feature("stand-in-takeover")
def test_with_no_other_master_the_front_door_is_replaced_as_before(play: Round) -> None:
    play.store.put_agent("sw", replace(play.second, state="finished"))
    gone(play)
    assert play.fail_over() == [f"moved master {play.front.name} off lost hive root"]
    assert play.acting() == FRONT
    assert play.states()[play.front.name] == "finished"
    assert play.front.execution_id in play.store.redis.hkeys(master_move.fenced("root"))
    assert (master_move.pending(play.store, "sw") or {})["to"] == "spare"


@pytest.mark.feature("stand-in-takeover")
def test_a_front_door_whose_hive_is_back_before_the_next_one_is_seated_stays_refused_and_fenced(play: Round) -> None:
    play.store.put_agent("sw", replace(play.second, state="finished"))
    gone(play)
    assert play.fail_over() == [f"moved master {play.front.name} off lost hive root"]
    assert stand_in.leased_by(play.store.redis, "sw") == ""
    play.beating.add("root")
    play.after(SECOND_MS)
    assert "End this session now" in seat_fence.refusal(play.store.redis, play.front.name, "sw")
    assert play.front.execution_id in play.store.redis.hkeys(master_move.fenced("root"))
    assert stand_in.leased_by(play.store.redis, "sw") == ""
    assert not stand_in.may_act_here("sw").may


@pytest.mark.feature("stand-in-takeover")
def test_a_master_two_that_is_starting_is_waited_for(play: Round) -> None:
    starting = replace(play.second, state="starting", launched_at=play.now.ms + 200 * SECOND_MS)
    gone(play)
    play.store.put_agent("sw", starting)
    assert play.fail_over() == []
    play.nothing_moved()
    play.after(master_start.deadline_ms(starting))
    assert play.fail_over() == [f"moved master {play.front.name} off lost hive root"]


@pytest.mark.feature("stand-in-takeover")
def test_a_front_door_lost_away_from_its_home_hive_is_replaced_as_before(play: Round) -> None:
    play.store.update("sw", master_hives=["spare", "root"])
    gone(play)
    assert play.fail_over() == [f"moved master {play.front.name} off lost hive root"]
    assert play.record().state == ""


@pytest.mark.feature("stand-in-takeover")
def test_the_duties_pass_on_when_the_hive_of_the_stand_in_goes_too(play: Round) -> None:
    play.beating.add("third")
    masters.MasterSeats(play.store.redis).set_count("sw", 3)
    play.sit("master-3", "third")
    play.beat()
    sent = InboxStore(play.store.redis, keep_seat=True).send("operator", FRONT, "how far along")
    own = InboxStore(play.store.redis, keep_seat=True).send("operator", SECOND, "for you")
    gone(play)
    play.fail_over()
    assert (play.acting(), play.where(sent.id)) == (SECOND, SECOND)
    play.lose("spare")
    play.after(299 * SECOND_MS)
    assert play.fail_over() == []
    play.after(2 * SECOND_MS)
    said = play.fail_over()
    assert f"moved master {play.second.name} off lost hive spare" in said
    assert (play.acting(), play.record().hive, play.record().home) == (THIRD, "third", "root")
    assert (play.where(sent.id), play.where(own.id)) == (THIRD, SECOND)
    assert len(play.told(THIRD)) == 1
    assert play.states()[play.front.name] == "working"
    assert [line["seat"] for line in stand_in.history(play.store.redis, "sw")] == [SECOND, THIRD]


@pytest.mark.feature("stand-in-takeover")
def test_mail_sent_to_the_former_stand_in_while_the_duties_pass_on_follows_them(play: Round) -> None:
    gone(play)
    play.fail_over()
    late = InboxStore(play.store.redis).send("operator", FRONT, "sent by a reader of the old record")
    assert play.where(late.id) == SECOND
    assert stand_in.pass_on(play.store.redis, "sw", 1, stand_in.Candidate(THIRD, "third"), play.now.ms)
    assert late.id in stand_in.take_mail(play.store, "sw")
    assert play.where(late.id) == THIRD
    assert stand_in.take_mail(play.store, "sw") == []


@pytest.mark.feature("stand-in-takeover")
def test_with_both_hives_gone_the_record_closes_and_the_front_door_is_replaced(play: Round) -> None:
    sent = InboxStore(play.store.redis, keep_seat=True).send("operator", FRONT, "how far along")
    gone(play)
    play.fail_over()
    gone(play, "spare")
    said = play.fail_over()
    assert [line for line in said if line.startswith("moved master")] == [
        f"moved master {play.front.name} off lost hive root",
        f"moved master {play.second.name} off lost hive spare",
    ]
    assert (play.acting(), play.record().state, play.where(sent.id)) == (FRONT, "", FRONT)
    assert seat_fence.replaced(play.store.redis, "sw", play.front.name)
    assert play.front.execution_id in play.store.redis.hkeys(master_move.fenced("root"))
    assert play.front.name in play.store.handoff("sw", MASTER)


@pytest.mark.feature("stand-in-takeover")
def test_a_front_door_whose_record_was_dropped_is_fenced_before_the_record_closes(play: Round) -> None:
    gone(play)
    play.fail_over()
    play.store.drop_agent("sw", play.front.name)
    gone(play, "spare")
    play.after(20 * MINUTE)
    play.fail_over()
    assert (play.acting(), play.record().state) == (FRONT, "")
    assert seat_fence.replaced(play.store.redis, "sw", play.front.name)
    assert play.front.execution_id in play.store.redis.hkeys(master_move.fenced("root"))


@pytest.mark.feature("stand-in-takeover")
def test_a_home_hive_that_beats_again_keeps_its_front_door_when_the_stand_in_is_lost(play: Round) -> None:
    gone(play)
    play.fail_over()
    play.lose("spare")
    play.beating.add("root")
    play.after(301 * SECOND_MS)
    play.fail_over()
    assert (play.acting(), play.record().state) == (FRONT, "")
    assert play.states()[play.front.name] == "working"
    assert not seat_fence.replaced(play.store.redis, "sw", play.front.name)


@pytest.mark.feature("stand-in-takeover")
@pytest.mark.parametrize("cut", ["open_record", "take_mail"])
def test_a_takeover_cut_after_any_write_is_finished_by_the_next_pass(
    play: Round, monkeypatch: pytest.MonkeyPatch, cut: str
) -> None:
    sent = InboxStore(play.store.redis, keep_seat=True).send("operator", FRONT, "how far along")
    gone(play)
    real = getattr(stand_in, cut)

    def dies(*args: Any) -> Any:
        real(*args)
        play.one_acts()
        raise RuntimeError("cut")

    with monkeypatch.context() as broken:
        broken.setattr(stand_in, cut, dies)
        with pytest.raises(RuntimeError, match="cut"):
            play.fail_over()
    assert play.acting() == SECOND
    play.run()
    play.run()
    assert play.where(sent.id) == SECOND
    assert len(play.told(SECOND)) == 1
    play.nothing_moved()


@pytest.mark.feature("stand-in-takeover")
@pytest.mark.parametrize("cut", ["close_record", "return_mail"])
def test_a_close_cut_after_any_write_is_finished_by_the_next_pass(
    play: Round, monkeypatch: pytest.MonkeyPatch, cut: str
) -> None:
    sent = InboxStore(play.store.redis, keep_seat=True).send("operator", FRONT, "how far along")
    gone(play)
    play.fail_over()
    gone(play, "spare")
    real = getattr(stand_in, cut)

    def dies(*args: Any) -> Any:
        real(*args)
        play.one_acts()
        raise RuntimeError("cut")

    with monkeypatch.context() as broken:
        broken.setattr(stand_in, cut, dies)
        with pytest.raises(RuntimeError, match="cut"):
            play.fail_over()
    play.fail_over()
    assert (play.acting(), play.where(sent.id)) == (FRONT, FRONT)
    assert seat_fence.replaced(play.store.redis, "sw", play.front.name)


@pytest.mark.feature("stand-in-takeover")
def test_a_stand_in_that_recycles_on_a_live_hive_keeps_the_duties(play: Round) -> None:
    gone(play)
    play.fail_over()
    play.store.put_agent("sw", replace(play.second, state="finished"))
    assert play.fail_over() == []
    assert (play.acting(), play.record().epoch) == (SECOND, 1)


def leaves(play: Round, master: AgentRecord) -> None:
    """The master hands off and its session ends, on a hive that goes on beating."""
    play.store.put_agent("sw", replace(master, state="finished"))
    play.on[master.hive] = [agent for agent in play.on[master.hive] if agent.name != master.name]
    play.beat()


def succeeds(play: Round, before: AgentRecord, state: str = "working") -> AgentRecord:
    """The next session of a seat, launched now on the same hive; its hooks report nothing yet."""
    name, at = play.store.next_name("sw", MASTER), play.now.ms
    place = {"hive": before.hive, "runtime_target": before.runtime_target, "started_at": at, "launched_at": at}
    new = AgentRecord(name, MASTER, before.task, seat=before.seat, state=state, **{**LAUNCH, **place})
    agent = play.store.start_execution("sw", new, before.execution_id)
    play.store.seats.occupy(before.seat, name, 1)
    return agent


def third_master(play: Round) -> None:
    play.beating.add("third")
    masters.MasterSeats(play.store.redis).set_count("sw", 3)
    play.sit("master-3", "third")
    play.beat()


def emptied(play: Round) -> None:
    """Master two stands in and left its seat, and the tick saw the empty seat once. Master three is live."""
    third_master(play)
    gone(play)
    play.fail_over()
    leaves(play, play.second)
    assert play.fail_over() == []
    assert (play.acting(), play.record().epoch) == (SECOND, 1)


def relieved(play: Round) -> list[str]:
    return [item.text for item in play.open_mail(SECOND) if f"{THIRD} acts as front door" in item.text]


@pytest.mark.feature("stand-in-takeover")
def test_the_duties_pass_on_once_the_seat_of_the_stand_in_stood_empty_past_the_grace(play: Round) -> None:
    sent = InboxStore(play.store.redis, keep_seat=True).send("operator", FRONT, "how far along")
    emptied(play)
    play.after(299 * SECOND_MS)
    assert play.fail_over() == []
    assert (play.acting(), relieved(play)) == (SECOND, [])
    play.after(2 * SECOND_MS)
    assert f"{THIRD} acts as front door after {SECOND}, whose seat stood empty past the grace" in play.fail_over()
    assert (play.acting(), play.record().hive, play.record().home) == (THIRD, "third", "root")
    assert not [item for item in play.open_mail(FRONT) if item.ref.startswith(stand_in.NOTE)]
    succeeds(play, play.second)
    for _ in range(3):
        play.after(MINUTE)
        play.fail_over()
        assert (play.where(sent.id), len(play.told(THIRD)), len(relieved(play))) == (THIRD, 1, 1)
    assert (play.acting(), play.record().epoch) == (THIRD, 2)
    assert [line["seat"] for line in stand_in.history(play.store.redis, "sw")] == [SECOND, THIRD]
    assert play.open_mail("operator") == []
    play.nothing_moved()


@pytest.mark.feature("stand-in-takeover")
def test_a_successor_inside_the_grace_keeps_the_duties_and_its_own_leave_counts_anew(play: Round) -> None:
    emptied(play)
    play.after(200 * SECOND_MS)
    successor = succeeds(play, play.second)
    play.on["spare"].append(successor)
    for _ in range(3):
        play.after(200 * SECOND_MS)
        assert play.fail_over() == []
    assert (play.acting(), play.record().epoch) == (SECOND, 1)
    leaves(play, successor)
    assert play.fail_over() == []
    play.after(299 * SECOND_MS)
    assert play.fail_over() == []
    assert (play.acting(), play.record().epoch) == (SECOND, 1)
    play.after(2 * SECOND_MS)
    assert play.fail_over()
    assert play.acting() == THIRD


@pytest.mark.feature("stand-in-takeover")
@pytest.mark.parametrize("before", [0, 7])
def test_a_front_door_back_at_the_same_moment_gets_the_duties_and_nobody_else(play: Round, before: int) -> None:
    emptied(play)
    play.after((301 - before) * SECOND_MS)
    play.beating.add("root")
    play.after(before * SECOND_MS)
    assert play.fail_over() == []
    assert play.acting() == SECOND
    play.after(10 * SECOND_MS)
    assert play.fail_over() == []
    stand_in.give_back("sw", play.store.config("sw"), play.store, play.runtime, play.now.ms)
    play.one_acts()
    assert (play.acting(), play.record().state) == (FRONT, "")
    assert [line["seat"] for line in stand_in.history(play.store.redis, "sw")] == [SECOND, FRONT]
    play.fail_over()
    assert (play.acting(), play.told(THIRD), relieved(play)) == (FRONT, [], [])


@pytest.mark.feature("stand-in-takeover")
@pytest.mark.parametrize("state", ["starting", "working"])
def test_successors_that_die_at_launch_do_not_hold_the_duties_for_ever(play: Round, state: str) -> None:
    emptied(play)
    tried = play.second
    for _ in range(2):
        tried = succeeds(play, tried, state)
        play.after(149 * SECOND_MS)
        assert play.fail_over() == []
        play.store.put_agent("sw", replace(tried, state="finished"))
    inside = succeeds(play, tried, state)
    play.after(4 * SECOND_MS)
    assert play.fail_over() == []
    assert play.acting() == SECOND
    play.store.put_agent("sw", replace(inside, state="finished"))
    succeeds(play, inside, state)
    assert play.fail_over()
    assert play.acting() == THIRD


@pytest.mark.feature("stand-in-takeover")
@pytest.mark.parametrize(("state", "acting"), [("starting", THIRD), ("working", SECOND)])
def test_a_successor_with_silent_hooks_holds_the_duties_past_its_deadline_only_when_it_works(
    play: Round, state: str, acting: str
) -> None:
    emptied(play)
    silent = succeeds(play, play.second, state)
    play.after(301 * SECOND_MS)
    names = [agent.name for agent in (*play.on["spare"], silent)]
    report = {"names": names, "panes": {}, "executions": {}, "observed_at": play.now.ms, "started_at": LAUNCHED - 1}
    play.store.redis.set(reports.key("spare"), json.dumps(report))
    play.fail_over()
    assert play.acting() == acting


@pytest.mark.feature("stand-in-takeover")
def test_a_stand_in_the_operator_still_talks_to_after_its_handoff_keeps_the_duties(play: Round) -> None:
    third_master(play)
    gone(play)
    play.fail_over()
    left = replace(play.second, state="finished")
    play.store.put_agent("sw", left)
    play.fail_over()
    for _ in range(7):
        idle.prompted(play.store.redis, "sw", left.name, play.now.ms)
        assert play.fail_over() == []
        assert play.acting() == SECOND
        play.after(MINUTE)
    leaves(play, left)
    assert play.fail_over() == []
    play.after(301 * SECOND_MS)
    assert play.fail_over()
    assert play.acting() == THIRD


@pytest.mark.feature("stand-in-takeover")
def test_an_empty_stand_in_seat_with_no_other_master_stays_open_for_its_successor(play: Round) -> None:
    gone(play)
    play.fail_over()
    leaves(play, play.second)
    for _ in range(3):
        assert play.fail_over() == []
        play.after(301 * SECOND_MS)
    assert (play.acting(), play.record().epoch) == (SECOND, 1)
    play.nothing_moved()


@pytest.mark.feature("stand-in-takeover")
@pytest.mark.parametrize("cut", ["pass_on", "take_mail"])
def test_a_pass_on_from_an_empty_seat_cut_after_any_write_is_finished_by_the_next_pass(
    play: Round, monkeypatch: pytest.MonkeyPatch, cut: str
) -> None:
    sent = InboxStore(play.store.redis, keep_seat=True).send("operator", FRONT, "how far along")
    emptied(play)
    play.after(301 * SECOND_MS)
    real = getattr(stand_in, cut)

    def dies(*args: Any) -> Any:
        real(*args)
        play.one_acts()
        raise RuntimeError("cut")

    with monkeypatch.context() as broken:
        broken.setattr(stand_in, cut, dies)
        with pytest.raises(RuntimeError, match="cut"):
            play.fail_over()
    assert play.acting() == THIRD
    play.fail_over()
    stand_in.take_mail(play.store, "sw")
    assert play.where(sent.id) == THIRD
    succeeds(play, play.second)
    play.fail_over()
    assert (len(play.told(THIRD)), len(relieved(play)), play.record().epoch) == (1, 1, 2)


@pytest.mark.feature("stand-in-takeover")
def test_a_stopped_return_tells_the_acting_master_nothing_again(play: Round) -> None:
    gone(play)
    play.fail_over()
    assert stand_in.mark_returning(play.store.redis, "sw", 1)
    assert stand_in.pass_on(play.store.redis, "sw", 2, stand_in.Candidate(SECOND, "spare"), play.now.ms)
    play.fail_over()
    assert len(play.told(SECOND)) == 1


@pytest.mark.feature("stand-in-takeover")
def test_a_draining_home_hive_orders_the_front_door_nowhere_while_master_two_can_take_over(play: Round) -> None:
    config = play.store.config("sw")
    hive(play.store, "spare", play.now.ms, login="one")
    play.store.put_agent("sw", replace(play.second, state="starting"))
    registry.update(play.store.redis, "root", ["draining=yes"], drain=registry.Drain("master", "maintenance"))
    ordered = f"ordered master {play.front.name} off draining hive root"
    assert master_move.drain_orders("sw", config, play.store, play.now.ms) == [ordered]
    play.store.put_agent("sw", play.second)
    [said] = master_move.drain_orders("sw", config, play.store, play.now.ms)
    assert said.startswith(f"withdrew the drain order of master {play.front.name}")
    assert not [item for item in play.open_mail(FRONT) if handoff_order.is_order(item)]
    assert master_move.drain_orders("sw", config, play.store, play.now.ms) == []
    ready = [takeover.stands_ready(play.store, "sw", agent, play.now.ms) for agent in (play.front, play.second)]
    assert ready == [True, False]
    gone(play)
    play.fail_over()
    assert play.acting() == SECOND


@pytest.mark.feature("stand-in-takeover")
@pytest.mark.parametrize("ready", [True, False])
def test_a_stop_of_the_home_hive_leaves_the_front_door_with_a_recovery_handoff_and_no_order(
    play: Round, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, ready: bool
) -> None:
    from scripts.hive import remove
    from tests.hive.test_remove import Clock, Run, _host

    if not ready:
        play.store.put_agent("sw", replace(play.second, state="finished"))
    play.store.put_agent("sw", replace(play.slave, state="finished"))
    sent = list[str]()
    order = remove._order

    def ordered(inbox: Any, held: Any, waiting: Any, text: str, on: str) -> None:
        sent.extend(agent.name for _, agent in waiting)
        order(inbox, held, waiting, text, on)

    monkeypatch.setattr(remove, "_order", ordered)
    monkeypatch.setattr(remove, "_running", lambda *_: True)
    host = replace(_host(Clock(play.store, "root", 99), Run(), tmp_path), wall=lambda: play.now.ms / 1000)
    said = remove.settle(play.store, "root", 30, host)
    assert set(sent) == (set() if ready else {play.front.name})
    assert ("stays, another master takes its duties" in said) is ready
    assert play.front.name in play.store.handoff("sw", MASTER)


@pytest.mark.feature("stand-in-takeover")
def test_a_smaller_swarm_never_retires_the_acting_seat(play: Round) -> None:
    gone(play)
    play.fail_over()
    play.store.update("sw", masters_step=12)
    for _ in range(3):
        master_scale.run("sw", play.store.config("sw"), play.store, play.runtime, tasks().state("sw"), play.now.ms)
        play.after(11 * MINUTE)
    assert masters.MasterSeats(play.store.redis).count("sw") == 2
    assert not [item for item in play.open_mail(SECOND) if "retires" in item.text]


@pytest.mark.feature("stand-in-takeover")
@pytest.mark.parametrize(("where", "rule"), [(stand_in, "candidate"), (takeover, "_after_empty")])
def test_the_live_check_plays_the_takeover_and_fails_once_nobody_takes_over(
    monkeypatch: pytest.MonkeyPatch, where: Any, rule: str
) -> None:
    from scripts.feature_checks import stand_in_takeover

    assert stand_in_takeover.main() == 0
    monkeypatch.setattr(where, rule, lambda *_: None)
    assert stand_in_takeover.main() == 1
