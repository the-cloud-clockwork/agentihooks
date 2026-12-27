"""A retire order for an agent its hive resumed: the tick runs on one hive, the agent and its processes on the other."""

import os
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any
from unittest.mock import Mock

import pytest

from hooks.proc import processes
from scripts import terminate_agent
from scripts.hive import reports
from scripts.hive.orders import DONE, FAILED, Ack, CommandOrder, Consumer, Orders
from scripts.swarm import lease, reaper
from scripts.swarm.runtime import HerdrRuntime
from scripts.swarm.store import AgentRecord, RedisStore, SwarmError
from scripts.swarm.tick import Placed
from scripts.swarm_v2.runtime import process
from scripts.swarm_v2.runtime.local import LocalHerdrRuntime
from tests.swarm.test_dead_resume import store as store
from tests.swarm.test_lost_pane import MINUTE, Herdr
from tests.swarm.test_reaper import plant as plant

pytestmark = pytest.mark.unit
HERE, THERE = "controller", "remote"
PANE, REOPENED = "w1:p1", "w2:p1"
CONVERSATION = "original-conversation"
Child = subprocess.Popen[bytes]


def _target(pid: int, host: str = THERE) -> dict[str, Any]:
    return {"host_id": host, **process.launch_target(pid, process.local_namespace(), processes())}


def _runs(child: Child) -> bool:
    return child.poll() is None


@dataclass
class Hives:
    """Swarm sw ticked on one hive, its engineer placed on another one that runs real processes in panes whose closing
    ends no process."""

    store: RedisStore
    plant: Callable[..., Child]
    monkeypatch: pytest.MonkeyPatch
    name: str
    herdr: Herdr = field(default_factory=Herdr)
    children: list[Child] = field(default_factory=list[Child])
    validated: bool = True

    @property
    def agent(self) -> AgentRecord:
        [found] = self.store.execution_registry.agents("sw")
        return found

    def start(self) -> Child:
        self.children.append(self.plant(env={"AGENTIHOOKS_AGENT_NAME": self.name}))
        return self.children[-1]

    def launch(self) -> None:
        """The first launch of the engineer, recorded with the process its hive acknowledged."""
        at = lease.now_ms(self.store) - 30 * MINUTE
        record = AgentRecord(self.name, "eng", "t1", seat="eng-1@sw", hive=THERE, state="working", pane_id=PANE)
        launched = replace(record, harness="claude", profile="engineer", started_at=at, launched_at=at)
        target = _target(self.start().pid)
        self.store.start_execution("sw", replace(launched, conversation_id=CONVERSATION, runtime_target=target))
        assert self.store.claim("sw", "t1", self.name, 600_000)

    def resume(self) -> Ack | None:
        """The engineer dies and its hive takes the order of the hub to reopen its conversation."""
        self.children[-1].kill()
        self.children[-1].wait()
        agent, orders = self.agent, Orders(self.store.redis)
        judged = (agent.name, agent.execution_id, agent.generation, "go on", agent.launched_at, agent.pane_id)
        orders.command(THERE, CommandOrder("resume:1", "resume", "sw", *judged))
        self.beat()
        return orders.command_ack(THERE, "resume:1")

    def retire(self, beats: bool = True) -> bool:
        """Whether the hub counts the engineer as retired after its order and one beat of the other hive."""
        hub: Any = HerdrRuntime(herdr=Mock(side_effect=RuntimeError("the pane is on another hive")))
        hub.hive = reports.Reports(self.store.redis)
        assert hub.retire(self.agent) is False
        if beats:
            self.beat()
        return hub.retire(self.agent)

    def beat(self) -> None:
        """One beat of the other hive: it takes the orders that wait for it."""
        with self.monkeypatch.context() as there:
            there.setenv("SWARM_HIVE_ID", THERE)
            runtime: Any = HerdrRuntime(herdr=lambda args: self.herdr(args, dict(os.environ)))
            runtime.resume = self._reopened
            consumer = Consumer(self.store.redis, THERE, LocalHerdrRuntime(runtime))
            consumer.offbeat = consumer.run_resume
            consumer.poll_commands()

    def sessions(self) -> list[terminate_agent.Session]:
        table = processes() if os.environ["SWARM_HIVE_ID"] == THERE else {}
        running = [table[child.pid] for child in self.children if _runs(child) and child.pid in table]
        return [
            terminate_agent.Session(CONVERSATION, "claude", self.name, found, "/repo", "alive") for found in running
        ]

    def _reopened(self, *_given: Any) -> Placed:
        child = self.start()
        self.herdr.panes[REOPENED] = self.name
        decision = {"validation": {"pid": child.pid}} if self.validated else {}
        at = lease.now_ms(self.store) - MINUTE
        return Placed(REOPENED, "claude", "account", profile_decision=decision, launched_at=at)


@pytest.fixture
def hives(store: RedisStore, plant: Callable[..., Child], monkeypatch: pytest.MonkeyPatch) -> Hives:
    monkeypatch.setenv("SWARM_HIVE_ID", HERE)
    monkeypatch.setattr(reaper, "scratch_homes", lambda *_given: [])
    found = Hives(store, plant, monkeypatch, store.next_name("sw", "eng"))
    monkeypatch.setattr(terminate_agent, "sessions", found.sessions)
    monkeypatch.setattr(terminate_agent, "herdr_pane", lambda _pid: (REOPENED, os.environ["HERDR_SOCKET_PATH"]))
    found.launch()
    return found


@pytest.mark.feature("hive-retire-ends-resumed-process")
def test_the_process_of_a_resumed_agent_is_gone_once_its_hive_answers_the_retire_order(hives: Hives) -> None:
    answered = hives.resume()
    assert answered is not None and answered.status == DONE
    assert _runs(hives.children[1])

    assert hives.retire() is True

    assert not _runs(hives.children[1])


@pytest.mark.feature("hive-retire-ends-resumed-process")
def test_a_resume_records_the_process_it_started(hives: Hives) -> None:
    hives.resume()
    assert (hives.agent.pane_id, hives.agent.runtime_target) == (REOPENED, _target(hives.children[1].pid))


@pytest.mark.feature("hive-retire-ends-resumed-process")
def test_a_process_the_record_does_not_name_is_ended_by_the_conversation_of_the_agent(hives: Hives) -> None:
    hives.children[0].kill()
    hives.children[0].wait()
    unrecorded = hives.start()

    assert hives.retire() is True

    assert not _runs(unrecorded)


@pytest.mark.feature("hive-retire-ends-resumed-process")
def test_a_retire_order_is_not_done_while_a_process_of_the_agent_runs(hives: Hives) -> None:
    hives.children[0].kill()
    hives.children[0].wait()
    unnamed = hives.plant()
    hives.children.append(unnamed)

    assert hives.retire() is False

    assert _runs(unnamed)


@pytest.mark.feature("hive-retire-ends-resumed-process")
def test_a_resume_whose_process_cannot_be_read_ends_it_and_is_refused(hives: Hives) -> None:
    before, hives.validated = hives.agent, False
    answered = hives.resume()
    assert answered is not None and answered.status == FAILED
    assert not _runs(hives.children[1])
    assert hives.agent == before


@pytest.mark.feature("hive-retire-ends-resumed-process")
def test_a_refused_resume_says_when_its_process_could_not_be_ended(
    hives: Hives, monkeypatch: pytest.MonkeyPatch
) -> None:
    hives.validated = False
    monkeypatch.setattr(reaper, "retire", lambda *_given: reaper.Outcome(process=9, refusal="survived SIGKILL: 9"))
    answered = hives.resume()
    assert answered is not None and answered.failure == "ambiguous: survived SIGKILL: 9"


@pytest.mark.feature("hive-retire-ends-resumed-process")
def test_a_number_that_now_belongs_to_another_program_is_never_ended(hives: Hives) -> None:
    hives.resume()
    hives.children[1].kill()
    hives.children[1].wait()
    other = hives.plant()
    agent = hives.agent
    recorded = {**agent.runtime_target, "pid": other.pid}
    hives.store.put_agent("sw", replace(agent, runtime_target=recorded, launched_at=agent.launched_at + 1))

    assert hives.retire() is True

    assert _runs(other)


@pytest.mark.feature("hive-retire-ends-resumed-process")
def test_a_hive_that_does_not_answer_ends_nobody(hives: Hives) -> None:
    hives.resume()
    assert hives.retire(beats=False) is False
    assert _runs(hives.children[1])


@pytest.mark.feature("hive-retire-ends-resumed-process")
def test_a_copy_read_before_the_resume_keeps_the_process_that_runs_now(hives: Hives) -> None:
    copy = hives.agent
    hives.resume()
    resumed = hives.agent

    hives.store.put_agent("sw", replace(copy, idle_ticks=3))

    assert hives.agent == replace(resumed, idle_ticks=3)


@pytest.mark.feature("hive-retire-ends-resumed-process")
@pytest.mark.parametrize("why", ["same launch", "another host", "no process named"])
def test_only_a_later_launch_on_the_same_host_moves_the_recorded_process(hives: Hives, why: str) -> None:
    agent = hives.agent
    later = agent.launched_at + (why != "same launch")
    host = "third" if why == "another host" else THERE
    target = {"host_id": host} if why == "no process named" else {**agent.runtime_target, "host_id": host, "pid": 1}
    if why == "no process named":
        hives.store.put_agent("sw", replace(agent, runtime_target=target, launched_at=later))
    else:
        with pytest.raises(SwarmError, match="immutable after binding"):
            hives.store.put_agent("sw", replace(agent, runtime_target=target, launched_at=later))
    assert hives.agent.runtime_target == agent.runtime_target


@pytest.mark.feature("hive-retire-ends-resumed-process")
@pytest.mark.parametrize("fault", ["", "old number kept", "older copy wins", "done unseen"])
def test_the_registered_check_fails_once_a_retire_order_misses_the_resumed_process(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    from scripts.feature_checks import resumed_retire
    from scripts.hive import orders
    from scripts.swarm import execution, fresh_proof

    if fault == "old number kept":
        monkeypatch.setattr(Consumer, "_resumed_target", lambda _self, held, _placed: held.runtime_target)
    elif fault == "older copy wins":
        monkeypatch.setattr(execution, "_same_host_process", lambda *_given: False)
    elif fault:
        monkeypatch.setattr(Consumer, "_retire", lambda *_given: orders.Ack(DONE, {}))
    assert fresh_proof.CHECKS["hive-retire-ends-resumed-process"] is resumed_retire.ends_resumed_process
    assert fresh_proof._observe("hive-retire-ends-resumed-process") is not bool(fault)
