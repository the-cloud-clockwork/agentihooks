"""A master on another hive whose pane is gone: the tick runs on one hive, the master and its process on the other."""

import json
import os
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from hooks.context import context_recycle
from hooks.proc import Process
from scripts import herdr_host, terminate_agent
from scripts.hive import registry, reports
from scripts.hive.orders import FAILED, CommandOrder, Consumer, Orders
from scripts.swarm import deliberate_exit, idle, lease, master_lock, reaper
from scripts.swarm.health import activity
from scripts.swarm.runtime import HerdrRuntime
from scripts.swarm.store import AgentRecord, RedisStore
from scripts.swarm.tick import Placed
from scripts.swarm_v2.runtime.base import Outcome, Status
from scripts.tick.steps import agents as agent_steps
from tests.swarm.test_dead_resume import store as store
from tests.swarm.test_lost_pane import GONE_AT, HELD_MINUTES, MINUTE, Herdr
from tests.swarm.test_tick import tasks

pytestmark = pytest.mark.unit
HERE, THERE = "controller", "remote"
PANE, REOPENED = "w1:p1", "w2:p1"
CONVERSATION = "original-conversation"


@dataclass
class Machine:
    """The hive the master runs on: its processes, its herdr and what its runtime was told to do."""

    running: list[int] = field(default_factory=lambda: [4242])
    herdr: Herdr = field(default_factory=Herdr)
    ended: list[int] = field(default_factory=list[int])
    resumed: list[AgentRecord] = field(default_factory=list[AgentRecord])
    stuck: bool = False
    reopens: bool = True


@dataclass
class Hives:
    """Swarm sw ticked on one hive, its front door master placed on another one."""

    store: RedisStore
    ledger: Any
    runtime: HerdrRuntime
    master: AgentRecord
    machine: Machine
    monkeypatch: pytest.MonkeyPatch

    def report(self, minute: float) -> None:
        """What the other hive publishes about the master at ``minute``, beside one more agent it runs."""
        running = [self.master.name] if self.machine.running else []
        pane = {"state": "working" if self.machine.herdr.panes else "unknown"}
        entry = {"name": self.master.name, "generation": self.master.generation, "reported": True, "pane": pane}
        body: dict[str, Any] = {
            "names": ["other@sw", *running],
            "panes": {},
            "executions": {self.master.execution_id: entry},
            "pane_ids": list(self.machine.herdr.panes),
            "process_namespace": "theirs",
            "observed_at": GONE_AT + int(minute * MINUTE),
            "started_at": 0,
        }
        self.store.redis.set(reports.key(THERE), json.dumps(body))

    def reap(self, minute: float) -> list[str]:
        """The actions of one reap pass that name the master, ``minute`` minutes after its pane closed."""
        rows = {task_id: dict(row) for task_id, row in self.ledger.rows.items()}
        at = GONE_AT + int(minute * MINUTE)
        actions = agent_steps._reap("sw", self.store, self.ledger, self.runtime, rows, at)
        return [action for action in actions if self.master.name in action]

    def beat(self, minute: float) -> None:
        """One beat of the other hive: it takes its orders, whose running marker of two minutes is over."""
        for key in list(self.store.redis.scan_iter("*:running")):
            self.store.redis.delete(key)
        with self.monkeypatch.context() as there:
            there.setenv("SWARM_HIVE_ID", THERE)
            there.setattr(lease, "now_ms", lambda _store: GONE_AT + int(minute * MINUTE))
            runtime = _runtime(self.machine, self.master.name)
            consumer = Consumer(self.store.redis, THERE, runtime)
            consumer.offbeat = consumer.run_resume
            consumer.poll_commands()

    def passes(self, *minutes: float) -> list[list[str]]:
        """The actions of one pass at each of ``minutes``, the other hive reporting before and beating after it."""
        found: list[list[str]] = []
        for minute in minutes:
            self.report(minute)
            found.append(self.reap(minute))
            self.beat(minute)
        return found

    def recorded(self) -> list[tuple[str, str]]:
        return [(agent.name, agent.pane_id) for agent in self.store.agents("sw") if agent.lane == "master"]

    def kept(self) -> bool:
        """Whether the master still runs under its record and was neither ended nor resumed."""
        untouched = (self.machine.running, self.machine.ended, self.machine.resumed) == ([4242], [], [])
        return untouched and self.recorded() == [(self.master.name, PANE)]


def _runtime(machine: Machine, name: str) -> Any:
    def retire(agent: AgentRecord, homes: Any = ()) -> bool:
        machine.ended.append(agent.profile_decision["validation"]["pid"])
        if not machine.stuck:
            machine.running.clear()
        return True

    def recover(agent: AgentRecord, *_given: Any) -> Outcome:
        if not machine.reopens:
            return Outcome("recover", Status.UNAVAILABLE, "local", None, "herdr never showed it")
        machine.resumed.append(agent)
        machine.running.append(5252)
        machine.herdr.panes[REOPENED] = name
        placed = Placed(REOPENED, "claude", "two", launched_at=agent.launched_at + 1)
        return Outcome("recover", Status.OK, "local", placed)

    runtime = Mock()
    runtime.herdr.retire.side_effect = retire
    runtime.recover.side_effect = recover
    runtime.reap.side_effect = lambda _name: Outcome("reap", Status.REFUSED if machine.running else Status.OK, "local")
    return runtime


def _session(name: str, pid: int) -> terminate_agent.Session:
    process = Process(pid, 1, pid, pid, 7, "S", "claude", ("claude",))
    return terminate_agent.Session(CONVERSATION, "claude", name, process, "/repo", "alive")


@pytest.fixture
def hives(store: RedisStore, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Hives:
    machine = Machine()
    monkeypatch.setenv("SWARM_HIVE_ID", HERE)
    monkeypatch.delenv("AGENTIHOOKS_MASTER_DOWN_MINUTES", raising=False)
    monkeypatch.setattr(activity, "default_root", lambda: tmp_path / os.environ["SWARM_HIVE_ID"])
    monkeypatch.setattr(context_recycle, "_used", lambda _session: 240_000)
    monkeypatch.setattr(reaper, "scratch_homes", lambda *_given: [])
    name = store.next_name("sw", "master")
    started = GONE_AT - 30 * MINUTE
    record = AgentRecord(name, "master", "master", seat="master@sw", hive=THERE, runtime_target={"host_id": THERE})
    launch = {"harness": "claude", "profile": "master", "account": "one", "conversation_id": CONVERSATION}
    master = store.start_execution(
        "sw", replace(record, state="working", pane_id=PANE, started_at=started, launched_at=started, **launch)
    )
    store.seats.occupy(master.seat, name, started)

    def sessions(*_given: Any, **_named: Any) -> list[terminate_agent.Session]:
        there = os.environ["SWARM_HIVE_ID"] == THERE
        return [_session(name, pid) for pid in machine.running] if there else []

    def pane_of(pid: int) -> tuple[str, str]:
        return PANE if pid == 4242 else REOPENED, os.environ["HERDR_SOCKET_PATH"]

    monkeypatch.setattr(terminate_agent, "sessions", sessions)
    monkeypatch.setattr(terminate_agent, "herdr_pane", pane_of)
    monkeypatch.setattr(herdr_host, "_cli", machine.herdr)
    store.redis.sadd(registry.INDEX, THERE)
    runtime: Any = HerdrRuntime(herdr=Mock(side_effect=RuntimeError("the pane is on another hive")))
    runtime.hive = reports.Reports(store.redis)
    return Hives(store, tasks(("t1", "eng")), runtime, master, machine, monkeypatch)


@pytest.mark.feature("remote-master-without-pane-resumes")
def test_a_master_of_another_hive_is_held_five_minutes_and_resumes_there_in_its_own_conversation(hives: Hives) -> None:
    assert hives.passes(*range(HELD_MINUTES)) == [[]] * HELD_MINUTES
    assert hives.kept()

    assert hives.passes(HELD_MINUTES) == [
        [f"ordered {hives.master.name} resumed on its hive: its process ran on after its pane was gone"]
    ]
    assert hives.machine.ended == [4242]
    assert [agent.conversation_id for agent in hives.machine.resumed] == [CONVERSATION]
    assert hives.recorded() == [(hives.master.name, REOPENED)]
    [resumed] = [agent for agent in hives.store.agents("sw") if agent.lane == "master"]
    assert (resumed.account, resumed.execution_id) == ("two", hives.master.execution_id)
    assert hives.store.seats.occupant("master@sw").occupant == hives.master.name
    assert hives.passes(6, 7, 12, 30) == [[]] * 4
    assert (hives.machine.ended, len(hives.machine.resumed)) == ([4242], 1)


@pytest.mark.feature("remote-master-without-pane-resumes")
def test_the_seat_is_kept_while_the_hive_reopens_the_master(hives: Hives) -> None:
    hives.passes(0)
    hives.report(HELD_MINUTES)
    hives.reap(HELD_MINUTES)
    hives.machine.running.clear()
    hives.report(HELD_MINUTES + 1)
    assert hives.reap(HELD_MINUTES + 1) == []
    assert hives.recorded() == [(hives.master.name, PANE)]


@pytest.mark.feature("remote-master-without-pane-resumes")
@pytest.mark.parametrize("why", ["silent hive", "unread pane list", "pane found again"])
def test_a_master_whose_hive_does_not_say_its_pane_is_gone_stays(hives: Hives, why: str) -> None:
    if why == "pane found again":
        hives.machine.herdr.panes[PANE] = hives.master.name
    for minute in (0, 5, 50):
        hives.report(minute)
        if why == "silent hive":
            hives.store.redis.delete(reports.key(THERE))
        elif why == "unread pane list":
            body = json.loads(hives.store.redis.get(reports.key(THERE)))
            hives.store.redis.set(reports.key(THERE), json.dumps({**body, "pane_ids": None}))
        hives.reap(minute)
        hives.beat(minute)
    assert hives.kept()


@pytest.mark.feature("remote-master-without-pane-resumes")
def test_a_pane_that_comes_back_starts_the_minutes_again(hives: Hives) -> None:
    hives.passes(0)
    hives.machine.herdr.panes[PANE] = hives.master.name
    hives.passes(3)
    del hives.machine.herdr.panes[PANE]
    assert hives.passes(4, 6, 8) == [[]] * 3
    assert hives.kept()
    hives.passes(9)
    assert len(hives.machine.resumed) == 1


@pytest.mark.feature("remote-master-without-pane-resumes")
def test_a_hive_that_never_takes_the_order_ends_nobody(hives: Hives) -> None:
    for minute in (0, 5, 6, 60):
        hives.report(minute)
        hives.reap(minute)
    assert hives.kept()
    assert hives.store.redis.xlen(Orders(hives.store.redis).commands(THERE)) == 1


@pytest.mark.feature("remote-master-without-pane-resumes")
def test_a_tool_call_only_its_own_hive_can_see_keeps_the_master_until_it_is_over(hives: Hives, tmp_path: Path) -> None:
    environ = {"AGENTIHOOKS_SWARM": "sw", "AGENTIHOOKS_AGENT_NAME": hives.master.name}
    activity.record("Bash", {"command": "ls"}, environ, tmp_path / THERE, GONE_AT, call_id="toolu_1")
    hives.passes(0, 5)
    assert hives.passes(6, 60) == [[]] * 2
    assert hives.kept()
    activity.finish(environ, tmp_path / THERE, GONE_AT + 60 * MINUTE, call_id="toolu_1")
    hives.passes(61)
    assert len(hives.machine.resumed) == 1


@pytest.mark.feature("remote-master-without-pane-resumes")
def test_a_declared_wait_keeps_the_master_until_it_is_over(hives: Hives) -> None:
    idle.declare_wait(hives.store.redis, "sw", hives.master.name, GONE_AT + 30 * MINUTE, "checks", GONE_AT)
    assert hives.passes(0, 5, 29) == [[]] * 3
    assert hives.kept()
    hives.passes(31)
    assert len(hives.machine.resumed) == 1


@pytest.mark.feature("remote-master-without-pane-resumes")
def test_a_master_the_operator_talks_to_is_kept(hives: Hives) -> None:
    hives.passes(0)
    idle.prompted(hives.store.redis, "sw", hives.master.name, GONE_AT + 4 * MINUTE)
    assert hives.passes(5, 8.9) == [[]] * 2
    assert hives.kept()
    hives.passes(9.1)
    assert len(hives.machine.resumed) == 1


@pytest.mark.feature("remote-master-without-pane-resumes")
@pytest.mark.parametrize("why", ["launch lock", "herdr down", "pane there"])
def test_what_the_hive_sees_when_it_takes_the_order_still_keeps_the_master(hives: Hives, why: str) -> None:
    hives.passes(0)
    hives.report(5)
    hives.reap(5)
    if why == "launch lock":
        with master_lock.held(hives.store, "sw", "master up"):
            hives.beat(5)
    else:
        hives.machine.herdr.down = why == "herdr down"
        hives.machine.herdr.panes = {PANE: hives.master.name} if why == "pane there" else {}
        hives.beat(5)
    assert hives.kept()


@pytest.mark.feature("remote-master-without-pane-resumes")
def test_a_process_that_does_not_end_gets_no_second_master_beside_it(hives: Hives) -> None:
    hives.machine.stuck = True
    hives.passes(0, 5)
    [[said]] = hives.passes(6)
    assert said.startswith(f"could not resume {hives.master.name} on its hive, retrying next tick: ")
    assert hives.machine.resumed == []
    assert hives.recorded() == [(hives.master.name, PANE)]


@pytest.mark.feature("remote-master-without-pane-resumes")
def test_a_master_its_hive_ended_but_could_not_reopen_frees_the_seat(hives: Hives) -> None:
    hives.machine.reopens = False
    hives.passes(0, 5)
    assert hives.machine.ended == [4242]
    assert hives.passes(6) == [[f"retired {hives.master.name}: its hive pane is gone"]]
    assert hives.recorded() == []


@pytest.mark.feature("remote-master-without-pane-resumes")
@pytest.mark.parametrize("why", ["no process", "finished"])
def test_a_master_that_runs_no_more_goes_at_once_as_before(hives: Hives, why: str) -> None:
    if why == "finished":
        hives.store.put_agent("sw", replace(hives.master, state="finished"))
    else:
        hives.machine.running.clear()
    hives.report(0)
    [said] = hives.reap(0)
    assert said.startswith(f"retired {hives.master.name}: its hive pane is gone")
    assert hives.recorded() == []


@pytest.mark.feature("remote-master-without-pane-resumes")
def test_a_resume_order_for_a_master_whose_seat_went_on_is_refused(hives: Hives) -> None:
    hives.store.seats.occupy("master@sw", "master@999", GONE_AT)
    master = hives.master
    order = CommandOrder(
        "resume:late", "resume", "sw", master.name, master.execution_id, 1, "", master.launched_at, PANE
    )
    order = replace(order, generation=master.generation)
    with hives.monkeypatch.context() as there:
        there.setenv("SWARM_HIVE_ID", THERE)
        ack = Consumer(hives.store.redis, THERE, _runtime(hives.machine, master.name)).command(order)
    assert ack.status == FAILED
    assert hives.kept()


@pytest.mark.feature("remote-master-without-pane-resumes")
def test_a_report_that_ends_while_the_pass_judges_the_master_ends_nobody(
    hives: Hives, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(agent_steps.tick, "_remote_gone_reason", lambda *_given: "its hive pane is gone")
    assert hives.reap(0) == []
    assert hives.kept()


@pytest.mark.feature("remote-master-without-pane-resumes")
def test_a_master_whose_hive_is_lost_goes_as_before(hives: Hives) -> None:
    hives.store.redis.hset(registry.key(THERE), "heartbeat_at", GONE_AT)
    [said] = hives.reap(61)
    assert said.startswith(f"retired {hives.master.name}: its hive stopped reporting")


@pytest.mark.feature("remote-master-without-pane-resumes")
def test_a_master_terminated_on_purpose_after_the_order_is_not_reopened(hives: Hives) -> None:
    hives.passes(0)
    hives.report(5)
    hives.reap(5)
    deliberate_exit.record(hives.store, "sw", hives.master.name, GONE_AT)
    hives.machine.running.clear()
    hives.beat(5)
    assert hives.machine.resumed == []
    hives.report(6)
    [said] = hives.reap(6)
    assert said.startswith(f"retired {hives.master.name}: its hive pane is gone")


@pytest.mark.feature("remote-master-without-pane-resumes")
@pytest.mark.parametrize("fault", ["", "dropped at once", "order refused", "tool call unseen"])
def test_the_registered_check_fails_once_a_master_of_another_hive_is_dropped_or_ended_early(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    from scripts.feature_checks import remote_paneless_master
    from scripts.swarm import fresh_proof, lost_pane

    if fault == "dropped at once":
        monkeypatch.setattr(lost_pane, "away", lambda *_given: None)
    elif fault == "order refused":
        monkeypatch.setattr(Consumer, "_holding", lambda *_given: None)
    elif fault:
        monkeypatch.setattr(lost_pane, "holds", lambda *_given: False)
    assert fresh_proof.CHECKS["remote-master-without-pane-resumes"] is remote_paneless_master.resumed
    assert fresh_proof._observe("remote-master-without-pane-resumes") is not bool(fault)
