from collections.abc import Callable
from dataclasses import replace
from typing import Any
from unittest.mock import Mock

import pytest

from hooks.context import context_recycle
from hooks.proc import processes
from scripts.hive.orders import DONE, FAILED, Ack, CommandOrder, Consumer, Orders
from scripts.swarm import dead_resume, lease
from scripts.swarm.runtime import HerdrRuntime
from scripts.swarm.store import AgentRecord, RedisStore, SwarmError
from scripts.swarm.tick import Placed
from scripts.swarm_v2.runtime import process
from scripts.swarm_v2.runtime.local import LocalHerdrRuntime
from tests.hive.test_resumed_retire import THERE, Hives, _runs
from tests.hive.test_resumed_retire import hives as hives
from tests.swarm.test_dead_resume import store as store
from tests.swarm.test_reaper import plant as plant
from tests.swarm.test_tick import FakeRuntime, tasks

pytestmark = pytest.mark.unit


@pytest.mark.feature("current-launch-process")
def test_first_admission_records_its_process(store: RedisStore, plant: Callable[..., Any]) -> None:
    name = store.next_name("sw", "eng")
    child = plant(env={"AGENTIHOOKS_AGENT_NAME": name})
    agent = AgentRecord(name, "eng", "t1", seat="eng-1@sw", profile_decision={"validation": {"pid": child.pid}})

    runtime: Any = FakeRuntime()
    saved = LocalHerdrRuntime(runtime).admit(store, "sw", agent)

    assert saved.runtime_target == process.launch_target(child.pid, process.local_namespace(), processes())
    assert store.execution_registry.get("sw", saved.execution_id) == saved


@pytest.mark.feature("current-launch-process")
@pytest.mark.parametrize("lane", ["eng", "master"])
@pytest.mark.parametrize("fault", ["", "namespace", "validation", "write"])
def test_local_reopen_records_the_process_it_started(
    store: RedisStore, plant: Callable[..., Any], monkeypatch: pytest.MonkeyPatch, lane: str, fault: str
) -> None:
    name = store.next_name("sw", lane)
    old = plant(env={"AGENTIHOOKS_AGENT_NAME": name})
    at = lease.now_ms(store)
    record = AgentRecord(
        name,
        lane,
        "t1",
        seat=f"{lane}-1@sw",
        conversation_id="saved-conversation",
        profile="engineer",
        started_at=at,
        launched_at=at,
        profile_decision={"validation": {"pid": old.pid}},
    )
    runtime: Any = FakeRuntime()
    original = LocalHerdrRuntime(runtime).admit(store, "sw", record)
    store.seats.occupy(original.seat, name, at)
    ledger = tasks(("t1", "eng"))
    ledger.rows["t1"].update(state="claimed", claimed_by=name)
    assert store.claim("sw", "t1", name, 600_000)
    monkeypatch.setattr(context_recycle, "_used", lambda _session: 0)
    old.kill()
    old.wait()
    current = plant(env={"AGENTIHOOKS_AGENT_NAME": name})
    runtime.resume = Mock(
        return_value=Placed(
            "reopened:pane",
            "claude",
            profile="engineer",
            launched_at=at + 1,
            profile_decision={"validation": {"pid": current.pid}},
        )
    )

    placed = runtime.resume.return_value
    runtime.retire = Mock()
    if fault == "namespace":
        monkeypatch.setattr(process, "local_namespace", lambda: "")
    elif fault == "validation":
        placed = replace(placed, profile_decision={})
        runtime.resume.return_value = placed
        table = processes()
        table[old.pid] = replace(table[current.pid], pid=old.pid, start_time=original.runtime_target["pid_start"] + 1)
        monkeypatch.setattr("hooks.proc.processes", lambda: table)
    elif fault == "write":
        monkeypatch.setattr(store, "put_agent", Mock(side_effect=SwarmError("write refused")))
    if fault:
        with pytest.raises(SwarmError):
            dead_resume.reopen("sw", store, ledger, runtime, original, at + 1)
        runtime.retire.assert_called_once()
        [retired] = runtime.retire.call_args.args
        assert (retired.pane_id, retired.profile_decision, retired.runtime_target) == (
            placed.pane_id,
            placed.profile_decision,
            {},
        )
        assert store.execution_registry.get("sw", original.execution_id) == original
    else:
        assert dead_resume.reopen("sw", store, ledger, runtime, original, at + 1)

        saved = store.execution_registry.get("sw", original.execution_id)
        assert saved.runtime_target == process.launch_target(current.pid, process.local_namespace(), processes())
        assert (saved.name, saved.generation, saved.conversation_id, saved.seat, saved.task, saved.started_at) == (
            original.name,
            original.generation,
            original.conversation_id,
            original.seat,
            original.task,
            original.started_at,
        )


def _reap(hives: Hives, reused: bool = False, incomplete: bool = False) -> Ack:
    agent = hives.agent
    order = CommandOrder("reap-current", "reap_execution", "sw", agent.name, agent.execution_id, agent.generation)
    receipt = Orders(hives.store.redis).launch_receipt(THERE, "sw", agent.execution_id, agent.generation)
    if not hives.store.redis.hexists(receipt, "ack"):
        hives.store.redis.hset(
            receipt,
            mapping={
                "ack": Ack(
                    "live",
                    agent.runtime_target,
                    execution={"pane_id": agent.pane_id},
                ).encode()
            },
        )
    with hives.monkeypatch.context() as there:
        there.setenv("SWARM_HIVE_ID", THERE)
        runtime = HerdrRuntime(herdr=lambda args: hives.herdr(args, {}))
        table = processes()
        if reused:
            pid = agent.runtime_target["pid"]
            table[pid] = replace(table[pid], start_time=table[pid].start_time + 1)
        local = LocalHerdrRuntime(runtime, table=lambda: table if reused else processes())
        consumer = Consumer(hives.store.redis, THERE, local)
        if incomplete:
            return consumer.reap_execution(order, replace(agent, runtime_target={"host_id": THERE}, pane_id=""))
        return consumer.command(order)


@pytest.mark.feature("current-launch-process")
def test_reap_uses_the_current_process_instead_of_the_first_receipt(hives: Hives) -> None:
    first = hives.agent
    resumed = hives.resume()
    assert resumed is not None and resumed.status == DONE
    current = hives.agent
    receipt = Orders(hives.store.redis).launch_receipt(THERE, "sw", first.execution_id, first.generation)
    hives.store.redis.hset(
        receipt,
        mapping={
            "ack": Ack(
                "live",
                first.runtime_target,
                execution={"pane_id": first.pane_id},
            ).encode()
        },
    )

    ack = _reap(hives)

    assert ack.status == DONE, ack.failure
    assert ack.target == current.runtime_target
    assert not _runs(hives.children[-1])


@pytest.mark.feature("current-launch-process")
def test_reap_reports_when_it_found_no_process(hives: Hives) -> None:
    resumed = hives.resume()
    assert resumed is not None and resumed.status == DONE
    child = hives.children[-1]
    child.kill()
    child.wait()

    ack = _reap(hives)

    assert ack.status == FAILED
    assert "nothing ended" in ack.failure


@pytest.mark.feature("current-launch-process")
def test_reap_never_ends_a_process_with_a_reused_number(hives: Hives) -> None:
    ack = _reap(hives, reused=True)

    assert ack.status != DONE
    assert _runs(hives.children[-1])


@pytest.mark.feature("current-launch-process")
def test_reap_uses_the_receipt_until_the_record_has_a_process(hives: Hives) -> None:
    ack = _reap(hives, incomplete=True)

    assert ack.status == DONE, ack.failure
    assert not _runs(hives.children[-1])
