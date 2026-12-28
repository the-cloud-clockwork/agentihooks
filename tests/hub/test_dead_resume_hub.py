import json
from collections.abc import Iterator
from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock

import pytest

pytestmark = pytest.mark.unit

HIVE = "hive"
NOW = 1_000_000
LAUNCHED = 900_000
LOOK_MS = 15_000


@pytest.fixture
def rig(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> Iterator[SimpleNamespace]:
    from hooks.context import context_recycle
    from scripts.events import memory
    from scripts.events.config import BusConfig
    from scripts.events.envelope import Envelope
    from scripts.hive import execution_events, registry, reports
    from scripts.hub import lifecycle, reconciler
    from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
    from tests.store_double import StoreDouble

    clock = Mock(return_value=NOW)
    bus = cast(Any, memory.open_bus(BusConfig()))
    monkeypatch.setattr(reconciler.BusConfig, "from_environ", lambda: SimpleNamespace(backend="nats"))
    monkeypatch.setattr(reconciler, "open_bus", lambda _: bus)
    monkeypatch.setattr(bus, "close", lambda: None)
    monkeypatch.setattr(context_recycle, "_used", lambda session: 240_000)
    store = RedisStore(StoreDouble())
    store.create(SwarmConfig("rig", "/repo", max_eng=1, max_ci=0, engine="events", repo_origin="/hive/repo"))
    name = store.next_name("rig", "eng")
    assert store.claim("rig", "task", name, 600_000)
    target_only = getattr(request, "param", False)
    admitted = store.start_execution(
        "rig",
        AgentRecord(
            name,
            "eng",
            "task",
            seat="eng-1@rig",
            state="starting",
            started_at=LAUNCHED,
            hive="" if target_only else HIVE,
            runtime_target={"host_id": HIVE} if target_only else {},
        ),
    )
    store.seats.occupy(admitted.seat, name, LAUNCHED)
    agent = replace(
        admitted,
        state="working",
        harness="claude",
        profile="engineer",
        account="a",
        pane_id="pane",
        launched_at=LAUNCHED,
        conversation_id="conversation",
        idle_ticks=5,
    )
    store.put_agent("rig", agent)
    row = {"id": "task", "state": "claimed", "claimed_by": name, "claim_generation": 7, "done": False}
    ledger: Any = SimpleNamespace(
        task=lambda slug, task_id: dict(row) if (slug, task_id) == ("rig", "task") else None, writes=[], notices=[]
    )

    def update(*args: Any, **kwargs: Any) -> None:
        ledger.writes.append((args, kwargs))
        row.update(args[2])

    ledger.update_task = update
    ledger.tasks_where = lambda _slug, states, fields: [dict(row)] if row["state"] in states else []
    ledger.notify = lambda slug, text: ledger.notices.append(text if slug == "rig" else f"{slug}: {text}")
    returned = []
    life = lifecycle.Lifecycle(bus, store, ledger, release=lambda *args: returned.append(args))
    started = Envelope(
        id="started",
        type="execution.started",
        swarm="rig",
        entity="execution",
        key=agent.execution_id,
        version=agent.generation,
        time=LAUNCHED,
        author=HIVE,
        data={
            "name": name,
            "task": "task",
            "hive": HIVE,
            "claim_key": "claim",
            "claim_revision": 1,
            "task_generation": 7,
        },
    )
    execution_events.started(bus, started)
    bus.state("spoke-work").create("claim", json.dumps({"state": "started", "claim_revision": 1}).encode())

    def report(pane_state: str = "exited") -> None:
        store.redis.sadd(registry.INDEX, HIVE)
        record = {"slug": "rig", "name": name, "generation": agent.generation, "pane": {"state": pane_state}}
        body = {"observed_at": clock(), "pane_ids": [], "executions": {agent.execution_id: record}}
        store.redis.set(reports.key(HIVE), json.dumps(body))

    report()
    react = reconciler.Reconciler(bus, store=store, lifecycle=life, clock=clock)
    yield SimpleNamespace(
        bus=bus,
        store=store,
        agent=agent,
        started=started,
        row=row,
        ledger=ledger,
        returned=returned,
        clock=clock,
        report=report,
        life=life,
        react=react,
    )
    store.redis.close()


def _commands(rig: SimpleNamespace) -> list[Any]:
    from scripts.hive.orders import CommandOrder, Orders

    entries = rig.store.redis.xrange(Orders(rig.store.redis).commands(HIVE))
    return [CommandOrder(**json.loads(fields["order"])) for _, fields in entries]


def _sent(rig: SimpleNamespace) -> list[str]:
    from scripts.hive.orders import Orders

    prefix = Orders(rig.store.redis).command_receipt(HIVE, "")
    keys = rig.store.redis.scan_iter(f"{prefix}resume:*")
    return sorted(key.removeprefix(prefix) for key in keys if not key.endswith(":running"))


def _next_pass(rig: SimpleNamespace, pane_state: str = "exited") -> None:
    rig.clock.return_value += 300_000
    rig.report(pane_state)
    rig.react.poll()


def _next_look(rig: SimpleNamespace, pane_state: str = "exited") -> None:
    rig.clock.return_value += LOOK_MS
    rig.report(pane_state)
    rig.react.poll()


def _back(rig: SimpleNamespace) -> None:
    """The hive's report after its pod started anew: it names no agent, as a hive does for those the hub admitted."""
    from scripts.hive import reports

    now = rig.clock()
    body = {"names": [], "panes": {}, "executions": {}, "observed_at": now, "started_at": now - 1}
    rig.store.redis.set(reports.key(HIVE), json.dumps(body))


def _hive(rig: SimpleNamespace, outcome: Any) -> tuple[Any, Mock]:
    from scripts.hive.orders import Consumer

    runtime = Mock()
    runtime.recover.return_value = outcome
    runtime.terminate.return_value = SimpleNamespace(ok=True)
    runtime.reap.return_value = SimpleNamespace(ok=True)
    consumer = Consumer(rig.store.redis, HIVE, runtime)
    consumer.offbeat = consumer.run_resume
    return consumer, runtime


def _resumed(launched_at: int = 1_150_000) -> Any:
    from scripts.swarm.tick import Placed
    from scripts.swarm_v2.runtime.base import Outcome, Status

    placed = Placed("pane-2", "claude", "a", launched_at=launched_at)
    return Outcome("recover", Status.OK, "local", placed)


@pytest.mark.feature("hub-dead-resume")
def test_a_dead_hub_started_agent_is_resumed_once_through_its_hive(rig: SimpleNamespace) -> None:
    from scripts.hub.reconciler import legacy_agents

    assert legacy_agents(rig.store, "rig") == []
    rig.react.poll()
    [order] = _commands(rig)
    assert (order.action, order.slug, order.name, order.execution_id, order.generation) == (
        "resume",
        "rig",
        rig.agent.name,
        rig.agent.execution_id,
        rig.agent.generation,
    )
    assert (order.launched_at, order.pane_id) == (LAUNCHED, "pane")
    assert rig.ledger.writes == rig.returned == []
    assert rig.row["claimed_by"] == rig.agent.name
    assert rig.store.claimant("rig", "task") == rig.agent.name
    assert [agent.name for agent in rig.store.agents("rig")] == [rig.agent.name]
    _next_look(rig)
    assert len(_sent(rig)) == 1
    assert rig.ledger.writes == rig.returned == []


@pytest.mark.feature("hub-dead-resume")
def test_the_hive_reopens_the_conversation_in_the_same_seat(rig: SimpleNamespace) -> None:
    from scripts.hive.orders import DONE, Orders
    from scripts.swarm_v2.runtime.base import Recovery

    rig.react.poll()
    [order] = _commands(rig)
    consumer, runtime = _hive(rig, _resumed())
    assert consumer.poll_commands() == 1
    agent, mode, config, text = runtime.recover.call_args.args
    assert (agent.name, agent.conversation_id, agent.seat, mode) == (
        rig.agent.name,
        "conversation",
        "eng-1@rig",
        Recovery.RESUME,
    )
    assert config.repo == "/hive/repo"
    assert "Continue your task in this conversation and seat" in text
    [resumed] = rig.store.agents("rig")
    assert (resumed.pane_id, resumed.launched_at, resumed.seat, resumed.idle_ticks) == (
        "pane-2",
        1_150_000,
        "eng-1@rig",
        0,
    )
    assert cast(Any, Orders(rig.store.redis).command(HIVE, order)).status == DONE
    _next_pass(rig, "working")
    assert len(_sent(rig)) == 1
    assert rig.ledger.writes == rig.returned == []


@pytest.mark.feature("hive-one-pod-resume")
@pytest.mark.parametrize("handed", [False, True])
def test_the_new_pod_of_a_one_pod_hive_resumes_a_lost_agent_unless_it_handed_off(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, handed: bool
) -> None:
    from scripts.hive import pod_identity, presence, registry
    from scripts.hub.hive_loss import HiveLoss

    acting = ["pod-old"]
    monkeypatch.setenv("AGENTIHOOKS_STATE_BACKEND", "redis")
    monkeypatch.setenv(pod_identity.SETTING, "true")
    monkeypatch.setattr(registry, "member_name", lambda: acting[0])
    monkeypatch.setattr(registry, "wall_ms", lambda: rig.clock())
    redis = rig.store.redis
    rig.store.put_agent("rig", replace(rig.agent, member="pod-old"))
    if handed:
        rig.store.put_handoff("rig", "task", "what is left", seat=rig.agent.seat)
    loss: Any = HiveLoss(rig.bus, rig.clock, rig.store)
    loss._emit = Mock(side_effect=lambda *sent: rig.life.handle(sent[1]))
    loss._report = Mock()
    loss.handle(replace(rig.started, data={**rig.started.data, "member": "pod-old"}))

    def beat() -> None:
        presence.beat(rig.bus, HIVE, rig.clock())
        registry.beat(redis, HIVE, {"heartbeat_at": rig.clock(), registry.WANTED: 1})
        registry.join(redis, HIVE, acting[0], rig.clock())

    beat()
    acting[0] = "pod-new"
    consumer, runtime = _hive(rig, _resumed())
    waited: list[int] = []
    for _ in range(20):
        rig.clock.return_value += 5_000
        beat()
        loss.poll()
        consumer.poll_commands()
        if _commands(rig) and not runtime.recover.called:
            waited.append(rig.clock() - NOW)

    assert bool(waited) is not handed
    assert handed or waited[0] < waited[-1] == registry.LIVE_MS

    assert not any(call.args[0] for call in loss._report.call_args_list)
    assert runtime.recover.called is not handed
    assert [agent.member for agent in rig.store.agents("rig")] == ([] if handed else ["pod-new"])
    assert len(rig.returned) == int(handed)
    assert rig.row["state"] == ("open" if handed else "claimed")


@pytest.mark.feature("hub-dead-resume")
def test_the_hive_runs_a_resume_order_off_its_heartbeat_and_keeps_it_until_answered(rig: SimpleNamespace) -> None:
    from scripts.hive.orders import DONE, Orders

    rig.react.poll()
    [order] = _commands(rig)
    consumer, runtime = _hive(rig, _resumed())
    consumer.offbeat = Mock()
    receipt = Orders(rig.store.redis).command_receipt(HIVE, order.id)
    assert consumer.poll_commands() == 1
    consumer.offbeat.assert_called_once_with(order)
    runtime.recover.assert_not_called()
    assert Orders(rig.store.redis).command(HIVE, order) is None
    assert consumer.poll_commands() == 1
    assert consumer.offbeat.call_count == 1
    rig.store.redis.delete(f"{receipt}:running")
    consumer.poll_commands()
    assert consumer.offbeat.call_count == 2
    consumer.run_resume(order)
    consumer.poll_commands()
    assert _commands(rig) == []
    assert cast(Any, Orders(rig.store.redis).command(HIVE, order)).status == DONE


@pytest.mark.feature("hub-dead-resume")
def test_an_order_without_a_judged_launch_parses_on_an_older_hive() -> None:
    from scripts.hive.orders import CommandOrder

    older = {"id", "action", "slug", "name", "execution_id", "generation", "text"}
    assert set(json.loads(CommandOrder("retire:x:1", "retire", "rig", "n", "x", 1).encode())) == older
    resume = json.loads(CommandOrder("resume:x:1:1", "resume", "rig", "n", "x", 1, "go", 5, "p").encode())
    assert (resume["launched_at"], resume["pane_id"]) == (5, "p")


@pytest.mark.feature("hub-dead-resume")
def test_a_resumed_pane_that_dies_again_orders_the_next_resume(rig: SimpleNamespace) -> None:
    rig.react.poll()
    consumer, _runtime = _hive(rig, _resumed(launched_at=LAUNCHED))
    consumer.poll_commands()
    _next_pass(rig)
    prefix = f"resume:{rig.agent.execution_id}:{rig.agent.generation}"
    assert _sent(rig) == [f"{prefix}:1", f"{prefix}:2"]
    assert rig.ledger.writes == rig.returned == []
    assert [agent.pane_id for agent in rig.store.agents("rig")] == ["pane-2"]


@pytest.mark.feature("hub-dead-resume")
@pytest.mark.parametrize(
    ("successor", "orders", "returned"),
    [("none", 1, 0), ("seat", 0, 1), ("claim", 0, 1), ("row", 0, 1), ("generation", 0, 1)],
)
def test_a_successors_work_is_never_resumed_by_the_old_agent(
    rig: SimpleNamespace, successor: str, orders: int, returned: int
) -> None:
    if successor == "seat":
        rig.store.seats.occupy(rig.agent.seat, "successor", 950_000)
    elif successor == "claim":
        rig.store.redis.set(rig.store.key("rig", "claim", "task"), "successor")
    elif successor == "row":
        rig.row["claimed_by"] = "successor"
    elif successor == "generation":
        rig.row["claim_generation"] = 8
    rig.react.poll()
    assert len(_sent(rig)) == orders
    assert len(rig.returned) == returned


@pytest.mark.feature("hub-dead-resume")
@pytest.mark.parametrize("change", ["claim", "relaunch"])
def test_the_hive_refuses_a_resume_the_hub_judged_on_another_record(rig: SimpleNamespace, change: str) -> None:
    from scripts.hive.orders import FOREIGN, Orders

    rig.react.poll()
    [order] = _commands(rig)
    if change == "claim":
        rig.store.redis.set(rig.store.key("rig", "claim", "task"), "successor")
    else:
        rig.store.put_agent("rig", replace(rig.agent, pane_id="pane-3", launched_at=LAUNCHED + 1))
    consumer, runtime = _hive(rig, _resumed())
    consumer.poll_commands()
    runtime.recover.assert_not_called()
    assert Orders(rig.store.redis).command(HIVE, order) == FOREIGN


@pytest.mark.feature("hub-dead-resume")
def test_a_deliberately_ended_hub_agent_is_not_resumed(rig: SimpleNamespace) -> None:
    from scripts.swarm import deliberate_exit

    deliberate_exit.record(rig.store, "rig", rig.agent.name, NOW)
    rig.react.poll()
    assert _sent(rig) == []
    assert rig.row["state"] == "open"
    assert len(rig.returned) == 1
    assert not deliberate_exit.recorded(rig.store, "rig", rig.agent.name)


@pytest.mark.feature("hub-deliberate-exit-retry")
@pytest.mark.parametrize("landed", [False, True], ids=["before-write", "after-write"])
def test_a_deliberate_exit_is_not_resumed_after_an_exit_mark_transport_error(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, landed: bool
) -> None:
    from scripts.events import memory
    from scripts.swarm import deliberate_exit

    saved = memory.MemoryStateStore.update

    def update(self: memory.MemoryStateStore, key: str, value: bytes, revision: int) -> int:
        if json.loads(value).get("state") == "exiting":
            if landed:
                saved(self, key, value, revision)
            raise ConnectionError("exit mark transport failed")
        return saved(self, key, value, revision)

    deliberate_exit.record(rig.store, "rig", rig.agent.name, NOW)
    event = _ended(rig, "retry", NOW)
    with monkeypatch.context() as patch:
        patch.setattr(memory.MemoryStateStore, "update", update)
        with pytest.raises(ConnectionError, match="exit mark transport failed"):
            rig.life.handle(event)
    rig.life.handle(event)
    rig.life.handle(event)
    assert _sent(rig) == []
    assert rig.row["state"] == "open"
    assert rig.row["claimed_by"] == ""
    assert len(rig.returned) == 1
    assert rig.returned[0][1:] == ("rig", rig.agent)
    assert len(rig.ledger.writes) == 1
    assert rig.store.redis.get(rig.store.key("rig", "claim", "task")) is None
    assert rig.store.redis.hget(rig.store.key("rig", "agents"), rig.agent.name) is None
    assert rig.store.execution_registry.get("rig", rig.agent.execution_id).state == "ended"
    assert not deliberate_exit.recorded(rig.store, "rig", rig.agent.name)


@pytest.mark.feature("hub-dead-resume")
@pytest.mark.parametrize("reason", ["lost", "hive-lost", "stopped"])
def test_an_agent_on_a_lost_hive_is_handed_to_a_fresh_agent(rig: SimpleNamespace, reason: str) -> None:
    exited = replace(
        rig.started,
        id=f"{reason}:started",
        type="execution.exited",
        time=NOW,
        data={**rig.started.data, "reason": reason},
    )
    rig.life.handle(exited)
    assert _sent(rig) == []
    assert rig.row["state"] == "open"
    assert len(rig.returned) == 1


@pytest.mark.feature("hub-dead-resume")
def test_a_failed_resume_hands_the_task_to_a_fresh_agent(rig: SimpleNamespace) -> None:
    from scripts.swarm_v2.runtime.base import Outcome, Status

    rig.react.poll()
    consumer, _runtime = _hive(rig, Outcome("recover", Status.REFUSED, "local", detail="no conversation"))
    consumer.poll_commands()
    _next_pass(rig)
    assert len(_sent(rig)) == 1
    assert rig.ledger.notices == [
        f"Starting a fresh agent after {rig.agent.name} ended because resume failed: no conversation."
    ]
    assert rig.row["state"] == "open"
    assert rig.row["claimed_by"] == ""
    assert len(rig.returned) == 1


@pytest.mark.feature("hub-dead-resume")
def test_an_unanswered_resume_hands_the_task_to_a_fresh_agent_at_its_deadline(rig: SimpleNamespace) -> None:
    from scripts.hive.orders import RESUME_DEADLINE_MS

    rig.react.poll()
    _next_look(rig)
    assert rig.ledger.writes == rig.returned == []
    rig.clock.return_value += RESUME_DEADLINE_MS
    _next_pass(rig)
    assert len(_sent(rig)) == 1
    assert rig.ledger.notices == [
        f"Starting a fresh agent after {rig.agent.name} ended because resume failed: its hive never answered."
    ]
    assert rig.row["state"] == "open"
    assert len(rig.returned) == 1


@pytest.mark.feature("hub-dead-resume")
def test_the_hive_reaps_a_live_process_of_the_name_before_it_resumes(rig: SimpleNamespace) -> None:
    from scripts.hive.orders import Orders
    from scripts.swarm_v2.runtime.base import Outcome, Status

    rig.react.poll()
    consumer, runtime = _hive(rig, _resumed())
    runtime.reap.return_value = Outcome("reap", Status.REFUSED, "local", detail="a process carrying it still runs")
    consumer.poll_commands()
    runtime.reap.assert_called_once_with(rig.agent.name)
    runtime.recover.assert_not_called()
    [order] = _commands(rig)
    assert cast(Any, Orders(rig.store.redis).command(HIVE, order)).target == {"host_id": HIVE}
    _next_pass(rig)
    assert rig.row["state"] == "open"
    assert rig.ledger.notices == [
        f"Starting a fresh agent after {rig.agent.name} ended because resume failed: a process carrying it still runs."
    ]


@pytest.mark.feature("hub-dead-resume")
def test_the_hive_ends_the_new_pane_when_a_successor_claims_during_the_resume(rig: SimpleNamespace) -> None:
    from scripts.hive.orders import FOREIGN, Orders

    rig.react.poll()
    [order] = _commands(rig)
    consumer, runtime = _hive(rig, _resumed())

    def claimed(*_args: Any) -> Any:
        rig.store.redis.set(rig.store.key("rig", "claim", "task"), "successor")
        return _resumed()

    runtime.recover.side_effect = claimed
    consumer.poll_commands()
    ended = runtime.terminate.call_args.args[0]
    assert (ended.name, ended.pane_id) == (rig.agent.name, "pane-2")
    assert Orders(rig.store.redis).command(HIVE, order) == FOREIGN


@pytest.mark.feature("hub-dead-resume")
def test_an_exit_read_before_the_resumed_launch_is_held(rig: SimpleNamespace) -> None:
    rig.react.poll()
    consumer, _runtime = _hive(rig, _resumed())
    consumer.poll_commands()
    stale = replace(
        rig.started, id="exited:started", type="execution.exited", time=LAUNCHED + 1, data=dict(rig.started.data)
    )
    rig.life.handle(stale)
    assert len(_sent(rig)) == 1
    assert rig.ledger.writes == rig.returned == []


def _ended(rig: SimpleNamespace, name: str, time: int) -> Any:
    return replace(rig.started, id=f"exited:{name}", type="execution.exited", time=time, data=dict(rig.started.data))


def _ordered_at(rig: SimpleNamespace) -> int:
    entry = rig.bus.state("spoke-work").get("claim")
    return json.loads(entry.value)["resume"]["ordered_at"]


@pytest.mark.feature("hub-dead-resume")
def test_an_exit_at_the_resumed_launch_orders_the_next_resume(rig: SimpleNamespace) -> None:
    rig.react.poll()
    consumer, _runtime = _hive(rig, _resumed())
    consumer.poll_commands()
    rig.life.handle(_ended(rig, "at-launch", 1_150_000))
    prefix = f"resume:{rig.agent.execution_id}:{rig.agent.generation}"
    assert _sent(rig) == [f"{prefix}:1", f"{prefix}:2"]
    assert rig.ledger.writes == rig.returned == []


@pytest.mark.feature("hub-dead-resume")
def test_an_exit_read_after_the_hive_answered_done_is_held(rig: SimpleNamespace) -> None:
    from scripts.hive.orders import DONE, Ack, Orders, answer

    rig.react.poll()
    [order] = _commands(rig)
    answer(rig.store.redis, Orders(rig.store.redis).command_receipt(HIVE, order.id), Ack(DONE, {"host_id": HIVE}))
    rig.life.handle(_ended(rig, "after-done", _ordered_at(rig) + 1))
    assert len(_sent(rig)) == 1
    assert rig.ledger.writes == rig.returned == []
    assert rig.ledger.notices == []


@pytest.mark.feature("hub-dead-resume")
def test_an_unanswered_resume_is_held_until_its_deadline_exactly(rig: SimpleNamespace) -> None:
    from scripts.hive.orders import RESUME_DEADLINE_MS

    rig.react.poll()
    ordered_at = _ordered_at(rig)
    rig.life.handle(_ended(rig, "before-deadline", ordered_at + RESUME_DEADLINE_MS - 1))
    assert rig.returned == []
    rig.life.handle(_ended(rig, "at-deadline", ordered_at + RESUME_DEADLINE_MS))
    assert len(rig.returned) == 1
    assert rig.ledger.notices == [
        f"Starting a fresh agent after {rig.agent.name} ended because resume failed: its hive never answered."
    ]


@pytest.mark.feature("hub-dead-resume")
@pytest.mark.parametrize("state", ["stopped", "stopping"])
def test_a_stopped_swarm_resumes_no_agent(rig: SimpleNamespace, state: str) -> None:
    rig.store.update("rig", state=state)
    rig.react.poll()
    assert _sent(rig) == []
    assert len(rig.returned) == 1


@pytest.mark.feature("hub-dead-resume")
def test_a_row_without_a_claim_generation_matches_the_first_generation(rig: SimpleNamespace) -> None:
    rig.row.pop("claim_generation")
    exited = replace(
        rig.started,
        id="exited:started",
        type="execution.exited",
        time=NOW,
        data={**rig.started.data, "task_generation": 0},
    )
    rig.life.handle(exited)
    assert len(_sent(rig)) == 1


@pytest.mark.feature("hub-dead-resume")
def test_the_legacy_gate_admits_a_dead_agent_that_still_holds_its_seat_and_claim(rig: SimpleNamespace) -> None:
    from scripts.swarm import dead_resume

    assert dead_resume.resumable(rig.store, "rig", rig.agent, rig.ledger) is True


@pytest.mark.feature("hub-dead-resume")
@pytest.mark.parametrize("rig", [True], indirect=True, ids=["runtime-target"])
def test_the_hub_finds_the_hive_of_a_record_placed_by_runtime_target(rig: SimpleNamespace) -> None:
    from scripts.swarm import deliberate_exit

    assert (rig.agent.hive, rig.agent.runtime_target) == ("", {"host_id": HIVE})
    exited = _ended(rig, "runtime-target", NOW)
    rig.life.handle(exited)
    [order] = _commands(rig)
    assert (order.action, order.name, order.execution_id) == ("resume", rig.agent.name, rig.agent.execution_id)
    deliberate_exit.record(rig.store, "rig", rig.agent.name, NOW)
    rig.life.handle(exited)
    assert len(_sent(rig)) == 1
    assert rig.row["state"] == "open"
    assert not deliberate_exit.recorded(rig.store, "rig", rig.agent.name)


@pytest.mark.feature("hub-dead-resume")
def test_the_resume_attempt_cap_hands_the_task_to_a_fresh_agent(rig: SimpleNamespace) -> None:
    from scripts.swarm.resume import RECOVERY_ATTEMPTS

    rig.react.poll()
    for attempt in range(RECOVERY_ATTEMPTS):
        assert len(_sent(rig)) == attempt + 1
        assert rig.ledger.writes == rig.returned == []
        consumer, _runtime = _hive(rig, _resumed(launched_at=rig.clock() + 1))
        consumer.poll_commands()
        _next_pass(rig)
    assert len(_sent(rig)) == RECOVERY_ATTEMPTS
    assert rig.row["state"] == "open"
    assert len(rig.returned) == 1


@pytest.mark.feature("hub-conversation-overlays")
def test_a_hub_admitted_agent_resumes_the_conversation_and_overlays_its_start_recorded(rig: SimpleNamespace) -> None:
    from scripts.hub.claims import Claims
    from scripts.swarm import fencing
    from scripts.swarm.tick import Placed
    from scripts.swarm_v2.runtime.base import Outcome, Recovery, Status

    admitted = replace(rig.agent, state="starting", pane_id="", launched_at=0, conversation_id="", overlays=[])
    fencing.write(rig.store, "rig", lambda doc: doc["executions"].update({admitted.execution_id: admitted.row()}))
    assert rig.store.execution("rig", admitted.execution_id) == admitted
    fields = {"pane_id": "pane", "launched_at": LAUNCHED, "conversation_id": "thread-a", "overlays": ["tuner"]}
    Claims(rig.store).handle(replace(rig.started, data={**rig.started.data, **fields}))
    [recorded] = rig.store.agents("rig")
    assert (recorded.state, recorded.conversation_id, recorded.overlays) == ("working", "thread-a", ["tuner"])

    rig.react.poll()
    consumer, runtime = _hive(rig, Outcome("recover", Status.OK, "local", Placed("pane-2", "claude", "a")))
    assert consumer.poll_commands() == 1

    held, mode, _config, _text = runtime.recover.call_args.args
    assert (held.conversation_id, held.overlays, held.seat, mode) == (
        "thread-a",
        ["tuner"],
        "eng-1@rig",
        Recovery.RESUME,
    )
    [resumed] = rig.store.agents("rig")
    assert (resumed.pane_id, resumed.conversation_id, resumed.overlays) == ("pane-2", "thread-a", ["tuner"])


@pytest.mark.feature("hub-follows-resume-orders")
def test_a_failed_resume_hands_the_task_to_a_fresh_agent_at_the_next_look_not_the_next_pass(
    rig: SimpleNamespace,
) -> None:
    from scripts.swarm_v2.runtime.base import Outcome, Status

    rig.react.poll()
    consumer, _runtime = _hive(rig, Outcome("recover", Status.REFUSED, "local", detail="no conversation"))
    consumer.poll_commands()
    _next_look(rig)
    assert rig.ledger.notices == [
        f"Starting a fresh agent after {rig.agent.name} ended because resume failed: no conversation."
    ]
    assert (rig.row["state"], rig.row["claimed_by"]) == ("open", "")
    assert len(rig.returned) == 1


@pytest.mark.feature("late-resume-gives-way-within-the-aim")
def test_an_unanswered_resume_gives_way_at_its_deadline_though_its_hive_reports_nothing_new(
    rig: SimpleNamespace,
) -> None:
    from scripts.hive.orders import RESUME_DEADLINE_MS

    rig.react.poll()
    rig.clock.return_value += RESUME_DEADLINE_MS - LOOK_MS
    rig.react.poll()
    assert rig.ledger.writes == rig.returned == []
    rig.clock.return_value += LOOK_MS
    rig.react.poll()
    assert rig.ledger.notices == [
        f"Starting a fresh agent after {rig.agent.name} ended because resume failed: its hive never answered."
    ]
    assert (rig.row["state"], rig.row["claimed_by"]) == ("open", "")
    assert len(rig.returned) == 1


@pytest.mark.feature("hub-follows-resume-orders")
def test_a_look_after_the_hive_resumed_the_agent_orders_no_second_resume_and_takes_nothing_away(
    rig: SimpleNamespace,
) -> None:
    rig.react.poll()
    consumer, _runtime = _hive(rig, _resumed())
    consumer.poll_commands()
    rig.clock.return_value = 1_200_000
    rig.react.poll()
    assert len(_sent(rig)) == 1
    assert rig.ledger.writes == rig.returned == []
    assert [agent.pane_id for agent in rig.store.agents("rig")] == ["pane-2"]


@pytest.mark.feature("hub-looks-when-a-hive-is-back")
def test_a_hive_back_on_a_new_pod_is_looked_at_within_one_look_not_one_pass(rig: SimpleNamespace) -> None:
    from scripts.hive import reports

    rig.report("working")
    rig.react.poll()
    _next_look(rig)
    assert _commands(rig) == []
    rig.clock.return_value += LOOK_MS
    rig.report()
    told = json.loads(rig.store.redis.get(reports.key(HIVE)))
    rig.store.redis.set(reports.key(HIVE), json.dumps({**told, "started_at": rig.clock() - 1}))
    rig.react.poll()
    [order] = _commands(rig)
    assert (order.action, order.name) == ("resume", rig.agent.name)


@pytest.mark.feature("hub-looks-when-a-hive-is-back")
def test_an_agent_launched_before_its_hives_pod_started_is_ended_with_no_startup_grace(rig: SimpleNamespace) -> None:
    from scripts.hive import reports

    assert rig.clock() - LAUNCHED < reports.STARTUP_MS
    _back(rig)
    rig.react.poll()
    [order] = _commands(rig)
    assert (order.action, order.name, order.pane_id) == ("resume", rig.agent.name, "pane")


@pytest.mark.feature("hub-looks-when-a-hive-is-back")
def test_an_agent_a_pod_older_than_its_launch_leaves_out_keeps_its_startup_grace(rig: SimpleNamespace) -> None:
    from scripts.hive import reports

    now = rig.clock()
    body = {"names": ["another"], "panes": {}, "executions": {}, "observed_at": now, "started_at": LAUNCHED - 1}
    rig.store.redis.set(reports.key(HIVE), json.dumps(body))
    rig.react.poll()
    assert _commands(rig) == []
    assert rig.ledger.writes == rig.returned == []


def _given_away(rig: SimpleNamespace) -> None:
    """The hub's look at the deadline of an unanswered resume order: the task goes to a fresh agent."""
    from scripts.hive.orders import RESUME_DEADLINE_MS

    rig.clock.return_value += RESUME_DEADLINE_MS
    rig.react.poll()
    assert len(rig.returned) == 1


@pytest.mark.feature("late-resume-may-not-act")
def test_a_hive_that_reads_a_resume_order_after_its_task_gave_way_reopens_nothing(rig: SimpleNamespace) -> None:
    from scripts.hive.orders import FOREIGN, Orders

    rig.react.poll()
    [order] = _commands(rig)
    _given_away(rig)
    consumer, runtime = _hive(rig, _resumed())
    consumer.poll_commands()
    runtime.recover.assert_not_called()
    assert rig.store.agents("rig") == []
    assert (rig.row["state"], rig.row["claimed_by"]) == ("open", "")
    assert Orders(rig.store.redis).command_ack(HIVE, order.id) == FOREIGN


@pytest.mark.feature("late-resume-may-not-act")
def test_a_resume_whose_task_gives_way_before_its_pane_is_recorded_ends_that_pane_and_records_nothing(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.hive.orders import FOREIGN, Orders
    from scripts.swarm import spawn_counts

    rig.react.poll()
    [order] = _commands(rig)
    consumer, runtime = _hive(rig, _resumed())
    monkeypatch.setattr(spawn_counts, "record", lambda *_args: _given_away(rig))
    consumer.poll_commands()
    assert rig.store.agents("rig") == []
    assert (rig.row["state"], rig.row["claimed_by"]) == ("open", "")
    ended = runtime.terminate.call_args.args[0]
    assert (ended.name, ended.pane_id) == (rig.agent.name, "pane-2")
    assert Orders(rig.store.redis).command_ack(HIVE, order.id) == FOREIGN
