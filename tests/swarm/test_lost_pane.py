"""A master whose launcher died: its process and its name live on, its pane is gone."""

import os
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import pytest

from hooks.proc import Process
from scripts import herdr_host, terminate_agent
from scripts.herdr_host import HerdrError
from scripts.swarm import idle, master_lock
from scripts.swarm.health import activity
from scripts.swarm.store import AgentRecord, RedisStore
from scripts.tick.steps import agents as agent_steps
from tests.swarm.test_dead_resume import ResumingRuntime, _dying_engineer
from tests.swarm.test_dead_resume import store as store

pytestmark = pytest.mark.unit
MINUTE = 60_000
GONE_AT = 60 * MINUTE
HELD_MINUTES = 5


@dataclass
class Herdr:
    """A herdr server holding ``panes``, each with the agent name it shows, that answers nothing while ``down``."""

    panes: dict[str, str] = field(default_factory=dict[str, str])
    down: bool = False

    def __call__(self, args: list[str], environ: dict[str, str]) -> dict[str, Any]:
        if self.down:
            raise HerdrError(f"herdr {args[0]} {args[1]}: no herdr server is running at {environ['HERDR_SOCKET_PATH']}")
        target = args[2]
        if args[:2] == ["pane", "get"] and target in self.panes:
            return {"pane": {"pane_id": target, "tab_id": "w1:t1", "workspace_id": "w1"}}
        named = {name: pane for pane, name in self.panes.items()}
        if args[:2] == ["agent", "get"] and target in {*self.panes, *named}:
            pane = target if target in self.panes else named[target]
            return {"agent": {"name": self.panes[pane], "pane_id": pane}}
        raise HerdrError(f"herdr {args[0]} {args[1]}: {args[0]} {target} not found")


@dataclass
class Seat:
    """The front door master of swarm sw, its process still running and its pane closed."""

    store: RedisStore
    ledger: Any
    runtime: ResumingRuntime
    master: AgentRecord
    herdr: Herdr
    beside: list[terminate_agent.Session]

    def reap(self, minute: float) -> list[str]:
        """The actions of one reap pass that name the master, ``minute`` minutes after its pane closed."""
        rows = {task_id: dict(row) for task_id, row in self.ledger.rows.items()}
        at = GONE_AT + int(minute * MINUTE)
        actions = agent_steps._reap("sw", self.store, self.ledger, self.runtime, rows, at)
        return [action for action in actions if self.master.name in action]

    def kept(self) -> bool:
        """Whether the master still runs under its record and was neither ended nor resumed."""
        recorded = self.master.name in {agent.name for agent in self.store.agents("sw")}
        untouched = self.runtime.killed == [] and self.runtime.resumed == []
        return recorded and untouched and self.master.name in self.runtime.live


def _session(name: str, pid: int) -> terminate_agent.Session:
    process = Process(pid, 1, pid, pid, 7, "S", "claude", ("claude",))
    return terminate_agent.Session("original-conversation", "claude", name, process, "/repo", "alive")


@pytest.fixture
def seat(store: RedisStore, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Seat:
    monkeypatch.setattr(activity, "default_root", lambda: tmp_path / "activity")
    monkeypatch.delenv("AGENTIHOOKS_MASTER_DOWN_MINUTES", raising=False)
    ledger, runtime, _ = _dying_engineer(store, monkeypatch, lane="master")
    master = next(agent for agent in store.agents("sw") if agent.lane == "master")
    herdr, beside = Herdr(), list[terminate_agent.Session]()
    session = _session(master.name, 4242)
    panes = {4242: master.pane_id}
    monkeypatch.setattr(
        terminate_agent, "sessions", lambda: [*([session] if master.name in runtime.live else []), *beside]
    )
    monkeypatch.setattr(
        terminate_agent, "herdr_pane", lambda pid: (panes.get(pid, ""), os.environ["HERDR_SOCKET_PATH"])
    )
    monkeypatch.setattr(herdr_host, "_cli", herdr)
    return Seat(store, ledger, runtime, master, herdr, beside)


@pytest.mark.feature("master-without-pane-resumes")
def test_a_master_with_no_pane_for_five_minutes_is_ended_and_resumes_its_own_conversation(seat: Seat) -> None:
    assert [seat.reap(minute) for minute in range(HELD_MINUTES)] == [[]] * HELD_MINUTES
    assert seat.kept()

    actions = seat.reap(HELD_MINUTES)

    assert actions == [
        f"ended {seat.master.name}: its process ran on after its pane was gone",
        f"resumed {seat.master.name}",
    ]
    assert seat.runtime.killed == [seat.master.name]
    [resumed] = seat.runtime.resumed
    assert (resumed.conversation_id, resumed.seat) == ("original-conversation", seat.master.seat)
    masters = [agent for agent in seat.store.agents("sw") if agent.lane == "master"]
    assert [(agent.name, agent.pane_id) for agent in masters] == [(seat.master.name, "reopened:pane")]
    assert seat.store.seats.occupant(seat.master.seat).occupant == seat.master.name


@pytest.mark.feature("master-without-pane-resumes")
def test_a_resumed_master_is_not_ended_again(seat: Seat) -> None:
    seat.reap(0)
    seat.reap(HELD_MINUTES)
    seat.herdr.panes["reopened:pane"] = seat.master.name
    assert [seat.reap(HELD_MINUTES + later) for later in (1, 6, 12)] == [[]] * 3
    assert len(seat.runtime.resumed) == 1


@pytest.mark.feature("master-without-pane-resumes")
def test_a_pane_that_comes_back_starts_the_minutes_again(seat: Seat) -> None:
    seat.reap(0)
    seat.herdr.panes[seat.master.pane_id] = seat.master.name
    seat.reap(3)
    del seat.herdr.panes[seat.master.pane_id]
    assert [seat.reap(minute) for minute in (4, 6, 8)] == [[]] * 3
    assert seat.kept()
    assert f"resumed {seat.master.name}" in seat.reap(9)


@pytest.mark.feature("master-without-pane-resumes")
@pytest.mark.parametrize("why", ["open pane", "moved pane", "herdr down", "no recorded pane", "other server"])
def test_a_master_whose_pane_is_not_known_to_be_gone_stays(
    seat: Seat, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    if why == "open pane":
        seat.herdr.panes[seat.master.pane_id] = seat.master.name
    elif why == "moved pane":
        seat.herdr.panes["w2:p9"] = herdr_host.agent_name(seat.master.name)
    elif why == "herdr down":
        seat.herdr.down = True
    elif why == "no recorded pane":
        seat.store.put_agent("sw", replace(seat.master, pane_id=""))
        monkeypatch.setattr(terminate_agent, "herdr_pane", lambda _pid: ("", os.environ["HERDR_SOCKET_PATH"]))
    else:
        monkeypatch.setattr(terminate_agent, "herdr_pane", lambda _pid: (seat.master.pane_id, "/elsewhere/herdr.sock"))
    assert [seat.reap(minute) for minute in (0, 5, 60)] == [[]] * 3
    assert seat.kept()


@pytest.mark.feature("master-without-pane-resumes")
def test_a_master_inside_a_tool_call_is_not_ended_until_the_call_is_over(seat: Seat) -> None:
    environ = {"AGENTIHOOKS_SWARM": "sw", "AGENTIHOOKS_AGENT_NAME": seat.master.name}
    activity.record("Bash", {"command": "ls"}, environ, None, GONE_AT, call_id="toolu_1")
    assert [seat.reap(minute) for minute in (0, 5, 60)] == [[]] * 3
    assert seat.kept()
    activity.finish(environ, None, GONE_AT + 61 * MINUTE, call_id="toolu_1")
    assert f"resumed {seat.master.name}" in seat.reap(61)


@pytest.mark.feature("master-without-pane-resumes")
def test_a_master_in_a_declared_wait_is_not_ended_until_the_wait_is_over(seat: Seat) -> None:
    idle.declare_wait(seat.store.redis, "sw", seat.master.name, GONE_AT + 30 * MINUTE, "checks", GONE_AT)
    assert [seat.reap(minute) for minute in (0, 5, 29)] == [[]] * 3
    assert seat.kept()
    assert f"resumed {seat.master.name}" in seat.reap(31)


@pytest.mark.feature("master-without-pane-resumes")
def test_a_master_the_operator_talks_to_is_not_ended(seat: Seat) -> None:
    seat.reap(0)
    idle.prompted(seat.store.redis, "sw", seat.master.name, GONE_AT + 4 * MINUTE)
    assert [seat.reap(minute) for minute in (5, 8.9)] == [[]] * 2
    assert seat.kept()
    assert f"resumed {seat.master.name}" in seat.reap(9.1)


@pytest.mark.feature("master-without-pane-resumes")
def test_a_starting_master_is_not_ended(seat: Seat) -> None:
    seat.store.put_agent("sw", replace(seat.master, state="starting"))
    assert [seat.reap(minute) for minute in (0, 5, 60)] == [[]] * 3
    assert seat.kept()


@pytest.mark.feature("master-without-pane-resumes")
def test_a_held_launch_lock_keeps_the_old_process_and_starts_no_second_master(seat: Seat) -> None:
    seat.reap(0)
    with master_lock.held(seat.store, "sw", "master up"):
        assert seat.reap(5) == []
        assert seat.kept()
    assert f"resumed {seat.master.name}" in seat.reap(6)


@pytest.mark.feature("master-without-pane-resumes")
@pytest.mark.parametrize("left", ["stuck", "duplicates"])
def test_a_process_that_does_not_end_never_gets_a_second_master_beside_it(seat: Seat, left: str) -> None:
    getattr(seat.runtime, left).add(seat.master.name)
    seat.reap(0)
    assert seat.reap(5) == [f"could not retire {seat.master.name}, retrying next tick"]
    assert seat.runtime.resumed == []
    assert seat.master.name in {agent.name for agent in seat.store.agents("sw")}


@pytest.mark.feature("master-without-pane-resumes")
def test_a_second_process_of_the_same_name_keeps_both(seat: Seat) -> None:
    seat.beside.append(_session(seat.master.name, 4343))
    assert [seat.reap(minute) for minute in (0, 5, 60)] == [[]] * 3
    assert seat.kept()


@pytest.mark.feature("master-without-pane-resumes")
def test_a_process_of_that_name_seen_after_the_end_stops_the_resume(
    seat: Seat, monkeypatch: pytest.MonkeyPatch
) -> None:
    aimed: list[int] = []

    def retire(agent: AgentRecord, homes: Any = ()) -> bool:
        aimed.append(agent.profile_decision["validation"]["pid"])
        seat.runtime.live.discard(agent.name)
        seat.beside.append(_session(agent.name, 4343))
        return True

    monkeypatch.setattr(seat.runtime, "retire", retire)
    seat.reap(0)
    assert seat.reap(5) == [f"could not retire {seat.master.name}, retrying next tick"]
    assert aimed == [4242]
    assert seat.runtime.resumed == []


@pytest.mark.feature("master-without-pane-resumes")
def test_a_tool_call_begun_just_before_the_end_still_keeps_the_master(
    seat: Seat, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = master_lock.held

    def held_late(*given: Any) -> Any:
        environ = {"AGENTIHOOKS_SWARM": "sw", "AGENTIHOOKS_AGENT_NAME": seat.master.name}
        activity.record("Bash", {"command": "ls"}, environ, None, GONE_AT, call_id="toolu_late")
        return held(*given)

    monkeypatch.setattr(master_lock, "held", held_late)
    seat.reap(0)
    assert seat.reap(5) == []
    assert seat.kept()


@pytest.mark.feature("master-without-pane-resumes")
def test_the_minutes_follow_the_setting_of_the_outage_pass(seat: Seat, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTIHOOKS_MASTER_DOWN_MINUTES", "2")
    assert [seat.reap(minute) for minute in (0, 1)] == [[]] * 2
    assert f"resumed {seat.master.name}" in seat.reap(2)


@pytest.mark.feature("master-without-pane-resumes")
@pytest.mark.parametrize("fault", ["", "never judged", "always judged"])
def test_the_registered_check_fails_once_a_master_without_a_pane_is_left_or_a_healthy_one_is_ended(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    from scripts.feature_checks import paneless_master
    from scripts.swarm import fresh_proof, lost_pane

    if fault == "never judged":
        monkeypatch.setattr(lost_pane, "orphan", lambda _agent: None)
    elif fault:
        monkeypatch.setattr(lost_pane, "holds", lambda *_given: False)
    assert fresh_proof.CHECKS["master-without-pane-resumes"] is paneless_master.resumed
    assert fresh_proof._observe("master-without-pane-resumes") is not bool(fault)
