"""The agent steps run the tick's hand written agent calls from the registry, in legacy order."""

import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.swarm import tick as tick_module
from scripts.swarm.store import AgentRecord
from scripts.tick import engine, registry
from scripts.tick.adapters.calls import LedgerCalls, RuntimeCalls
from scripts.tick.adapters.fakes import fake_tools
from scripts.tick.deadline import Deadline
from scripts.tick.engine import StepRecord
from scripts.tick.step import Context, Domain, Lane, Result, Write
from scripts.tick.steps import AGENTS, PASS, TASKS, CallStep, actions, actions_of, agents
from scripts.tick.steps import agents as agent_steps

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]


class _State:
    def __init__(self, state: dict[str, object]) -> None:
        self.state = state

    def read(self, domain: Domain, key: str) -> object | None:
        return self.state.get(key) if domain == PASS else None


class _Runtime:
    def live_names(self) -> set[str]:
        return {"engineer@a1b2c3-0001"}


def _state(engine_name: str = "tick") -> dict[str, object]:
    return {
        "slug": "sw",
        "config": SimpleNamespace(engine=engine_name),
        "store": "store",
        "ledger": "ledger",
        "runtime": _Runtime(),
        "rows": {"t1": {}},
        "now_ms": 7,
    }


def _ctx(state: dict[str, object]) -> Context:
    return Context(_State(state), Deadline.after(60.0), fake_tools())


def _fakes(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, tuple[Any, ...]]]:
    seen: list[tuple[str, tuple[Any, ...]]] = []

    def fake(name: str, result: list[str] | None) -> Any:
        def call(*args: Any) -> list[str] | None:
            seen.append((name, args))
            return result

        call.__qualname__ = name
        return call

    monkeypatch.setattr(agent_steps, "_reap", fake("reap", ["reaped"]))
    monkeypatch.setattr(tick_module.resume, "recover_outages", fake("recover", ["recovered"]))
    monkeypatch.setattr(agent_steps, "_strays", fake("strays", ["stray"]))
    monkeypatch.setattr(tick_module.failed_panes, "sweep", fake("panes", ["pane"]))
    monkeypatch.setattr(agent_steps, "_orphans", fake("orphans", ["orphan"]))
    monkeypatch.setattr(agent_steps, "_conversations", fake("conversations", None))
    monkeypatch.setattr(agent_steps, "_session_models", fake("models", ["model"]))
    monkeypatch.setattr(tick_module.transfers, "observe", fake("transfers", ["transfer"]))
    monkeypatch.setattr(tick_module.transfers, "prune", lambda *args: [])
    return seen


def test_the_agent_steps_sit_in_their_groups_in_legacy_order() -> None:
    assert [step.name for step in engine.group_steps("agents")] == [
        "reap",
        "recover outages",
        "strays",
        "failed panes",
    ]
    assert [step.name for step in engine.group_steps("tasks")][:1] == ["orphans"]
    assert [step.name for step in engine.group_steps("close")][:3] == [
        "conversations",
        "session models",
        "handoff transfers",
    ]
    assert len(agents.STEPS) == 8


def test_the_agents_group_runs_its_calls_with_the_pass_state(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _fakes(monkeypatch)
    state = _state()
    ctx = _ctx(state)
    found = actions(engine.run_group("agents", ctx))
    assert found == ["reaped", "recovered", "stray", "pane"]
    handed = seen[0][1][-1]
    assert isinstance(handed, Deadline)
    assert handed.expires_at <= ctx.deadline.expires_at
    ledger, runtime = seen[0][1][2:4]
    assert isinstance(ledger, LedgerCalls)
    assert isinstance(runtime, RuntimeCalls)
    assert (ledger.deadline, runtime.deadline) == (handed, handed)
    assert seen == [
        ("reap", ("sw", "store", ledger, runtime, {"t1": {}}, 7, handed)),
        ("recover", ("sw", "store", "ledger", state["runtime"], {"t1": {}}, 7)),
        ("strays", ("sw", state["config"], "store", state["runtime"])),
        ("panes", ("sw", "store", state["runtime"], 7)),
    ]


@pytest.mark.feature("master-operator-grace-window")
def test_a_message_after_an_accepted_handoff_holds_the_master_close() -> None:
    """His case, 23 December: the handoff is accepted outside the window (not held at submission), then a message
    at 361s restarts the counter; the close waits out the new window and lands only once it passes."""
    from dataclasses import replace

    from scripts.swarm import idle
    from scripts.swarm.store import MASTER, AgentRecord, RedisStore, SwarmConfig
    from tests.store_double import StoreDouble
    from tests.swarm.test_tick import FakeRuntime, tasks

    store = RedisStore(StoreDouble())
    store.create(SwarmConfig("sw", "/repo", max_eng=0, max_ci=0))
    finished = AgentRecord("master@a1b2c3-0001", MASTER, MASTER, pane_id="w1:p1", seat="master@sw", started_at=1)
    store.put_agent("sw", finished)
    runtime = FakeRuntime()
    runtime.live.add(finished.name)
    idle.prompted(store.redis, "sw", finished.name, 0)
    finished = replace(finished, state="finished")
    store.put_agent("sw", finished)
    idle.prompted(store.redis, "sw", finished.name, 361_000)

    held = agent_steps._reap_agent(
        agent_steps._Reaping("sw", store, tasks(), runtime, {}, runtime.live_names(), 660_000), finished
    )
    assert held == []
    assert [a.state for a in store.agents("sw")] == ["finished"]
    assert runtime.killed == []

    closed = agent_steps._reap_agent(
        agent_steps._Reaping("sw", store, tasks(), runtime, {}, runtime.live_names(), 661_000), finished
    )
    assert closed == [f"retired {finished.name}"]
    assert store.agents("sw") == []
    assert runtime.killed == [finished.name]


@pytest.mark.feature("master-operator-grace-window")
def test_a_master_still_working_the_turn_his_message_started_is_held_past_300_seconds() -> None:
    from scripts.swarm import idle
    from scripts.swarm.store import MASTER, AgentRecord, RedisStore, SwarmConfig
    from tests.store_double import StoreDouble
    from tests.swarm.test_tick import FakeRuntime, tasks

    store = RedisStore(StoreDouble())
    store.create(SwarmConfig("sw", "/repo", max_eng=0, max_ci=0))
    agent = AgentRecord(
        "master@a1b2c3-0001", MASTER, MASTER, pane_id="w1:p1", seat="master@sw", started_at=1, state="finished"
    )
    store.put_agent("sw", agent)
    runtime = FakeRuntime()
    runtime.live.add(agent.name)
    idle.prompted(store.redis, "sw", agent.name, 0)
    idle.beat(store.redis, "sw", agent.name, idle.WORKING, 350_000)

    held = agent_steps._reap_agent(
        agent_steps._Reaping("sw", store, tasks(), runtime, {}, runtime.live_names(), 400_000), agent
    )
    assert held == []
    assert store.agents("sw") == [agent]

    idle.answered(store.redis, "sw", agent.name, 450_000)
    closed = agent_steps._reap_agent(
        agent_steps._Reaping("sw", store, tasks(), runtime, {}, runtime.live_names(), 750_000), agent
    )
    assert closed == [f"retired {agent.name}"]
    assert store.agents("sw") == []


def _starting_master(monkeypatch: pytest.MonkeyPatch, path: str, held: bool = True) -> tuple[Any, Callable[[int], str]]:
    """A live master whose record stayed starting, the operator's message at 0, and one reap of it on ``path`` that
    answers the state it was ended in, else the state it kept."""
    from scripts.swarm import idle, operator_grace
    from scripts.swarm.store import MASTER, AgentRecord, RedisStore, SwarmConfig
    from tests.store_double import StoreDouble
    from tests.swarm.test_tick import FakeRuntime, tasks

    store: Any = RedisStore(StoreDouble())
    store.create(SwarmConfig("sw", "/repo", max_eng=0, max_ci=0))
    master = AgentRecord(
        "master@a1b2c3-0001", MASTER, MASTER, pane_id="w1:p1", seat="master@sw", started_at=1, state="starting"
    )
    store.put_agent("sw", master)
    runtime = FakeRuntime()
    runtime.live.add(master.name)
    idle.prompted(store.redis, "sw", master.name, 0)
    idle.beat(store.redis, "sw", master.name, idle.WORKING, 200_000)
    if held:
        operator_grace.hand_off(store, "sw", master, 200_000)
    ended: list[str] = []

    def end(*arguments: Any) -> list[str]:
        ended.append(next(a for a in arguments if isinstance(a, AgentRecord)).state)
        return []

    monkeypatch.setattr(agent_steps, "_stop_ended", end)
    monkeypatch.setattr(agent_steps.tick, "_retire_ended", end)
    judge: Any = agent_steps._reap_agent if path == "legacy" else agent_steps._reap_admitted

    def reap(now_ms: int) -> str:
        listed = store.agents("sw")[0]
        judge(agent_steps._Reaping("sw", store, tasks(), runtime, {}, runtime.live_names(), now_ms), listed)
        return ended[-1] if ended else store.agents("sw")[0].state

    return SimpleNamespace(store=store, name=master.name, ended=ended), reap


@pytest.mark.feature("master-operator-grace-window")
@pytest.mark.parametrize("path", ["legacy", "admitted"])
def test_a_held_handoff_of_a_starting_master_completes_once_he_is_quiet_and_answered(
    monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    from scripts.swarm import idle

    rig, reap = _starting_master(monkeypatch, path)
    idle.answered(rig.store.redis, "sw", rig.name, 250_000)
    assert reap(549_000) == "starting"
    assert reap(551_000) == "finished"
    assert rig.store.agents("sw")[0].state == "finished"


@pytest.mark.feature("master-operator-grace-window")
@pytest.mark.parametrize("path", ["legacy", "admitted"])
def test_a_held_handoff_of_a_starting_master_waits_for_its_unfinished_answer(
    monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    from scripts.swarm import idle

    rig, reap = _starting_master(monkeypatch, path)
    assert reap(301_000) == "starting"
    idle.answered(rig.store.redis, "sw", rig.name, 310_000)
    assert reap(609_000) == "starting"
    assert reap(611_000) == "finished"


@pytest.mark.feature("master-operator-grace-window")
@pytest.mark.parametrize("path", ["legacy", "admitted"])
def test_a_starting_master_with_no_held_handoff_is_left_to_its_start_watch(
    monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    rig, reap = _starting_master(monkeypatch, path, held=False)
    assert reap(900_000) == "starting"
    assert rig.ended == []


@pytest.mark.feature("registry-update-skips-ended-execution")
def test_a_hub_admitted_agent_dropped_while_the_reap_holds_its_pass_start_copy_is_not_relisted() -> None:
    from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
    from tests.store_double import StoreDouble
    from tests.swarm.test_tick import FakeRuntime, tasks

    live_store = RedisStore(StoreDouble())
    live_store.create(SwarmConfig("sw", "/repo", max_eng=2, max_ci=1))
    agent = live_store.start_execution(
        "sw", AgentRecord(live_store.next_name("sw", "eng"), "eng", "t1", seat="eng-1@sw", started_at=1)
    )
    runtime = FakeRuntime()
    runtime.live.add(agent.name)
    live_store.drop_agent("sw", agent.name, at=10)
    dropped = live_store.execution("sw", agent.execution_id)
    judging = agent_steps._Reaping(
        "sw", live_store, tasks(("t1", "eng")), runtime, {"t1": {}}, runtime.live_names(), 100
    )
    agent_steps._reap_admitted(judging, agent)
    assert live_store.execution("sw", agent.execution_id) == dropped
    assert agent.name not in {a.name for a in live_store.agents("sw")}


@pytest.mark.feature("agent-record-launch-survives-old-copy")
@pytest.mark.parametrize("state", ["starting", "launching"])
def test_a_launch_recorded_while_the_reap_holds_its_pass_start_copy_stays_recorded(state: str) -> None:
    from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
    from tests.store_double import StoreDouble
    from tests.swarm.test_tick import FakeRuntime, tasks

    live_store = RedisStore(StoreDouble())
    live_store.create(SwarmConfig("sw", "/repo", max_eng=2, max_ci=1))
    name = live_store.next_name("sw", "eng")
    copy = live_store.start_execution("sw", AgentRecord(name, "eng", "t1", seat="eng-1@sw", state=state, started_at=1))
    runtime = FakeRuntime()
    runtime.live.add(name)
    launch = {"state": "working", "pane_id": "w1:p3", "launched_at": 50}
    assert live_store.execution_registry.set_launch("sw", copy.execution_id, launch, only_from=state)
    judging = agent_steps._Reaping(
        "sw", live_store, tasks(("t1", "eng")), runtime, {"t1": {}}, runtime.live_names(), 100
    )

    agent_steps._reap_admitted(judging, copy)

    [agent] = live_store.agents("sw")
    assert (agent.state, agent.pane_id, agent.launched_at) == ("working", "w1:p3", 50)


@pytest.mark.feature("agent-record-older-copy-never-wins")
def test_a_write_from_a_copy_read_before_a_rebind_keeps_the_pane_of_the_resumed_process() -> None:
    from dataclasses import replace

    from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
    from tests.store_double import StoreDouble

    live_store = RedisStore(StoreDouble())
    live_store.create(SwarmConfig("sw", "/repo", max_eng=2, max_ci=1))
    record = AgentRecord(live_store.next_name("sw", "eng"), "eng", "t1", seat="eng-1@sw", started_at=1)
    launched = replace(record, pane_id="w1:p3", launched_at=50, conversation_id="thread-a")
    copy = live_store.start_execution("sw", launched)
    runtime = SimpleNamespace(conversations=lambda: {"w9:p9": "thread-a"})
    assert tick_module._rebind("sw", live_store, runtime, copy, 77).pane_id == "w9:p9"

    live_store.put_agent("sw", replace(copy, idle_ticks=2))

    [agent] = live_store.agents("sw")
    assert (agent.pane_id, agent.idle_ticks) == ("w9:p9", 2)


def test_the_orphans_step_runs_outside_the_events_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _fakes(monkeypatch)
    step = engine.group_steps("tasks")[0]
    assert step.run(_ctx(_state())) == Result((Write(actions_of("orphans"), "orphans", ["orphan"]),))
    assert seen == [("orphans", ("sw", "store", "ledger", {"t1": {}}))]


@pytest.mark.feature("swarm-tick-events-orphans")
def test_the_orphans_step_runs_under_the_events_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _fakes(monkeypatch)
    step = engine.group_steps("tasks")[0]
    assert step.run(_ctx(_state(tick_module.EVENTS_ENGINE))) == Result(
        (Write(actions_of("orphans"), "orphans", ["orphan"]),)
    )
    assert seen == [("orphans", ("sw", "store", "ledger", {"t1": {}}))]


def test_the_close_group_keeps_sessions_and_transfers_current(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _fakes(monkeypatch)
    state = _state()
    assert actions(engine.run_group("close", _ctx(state))) == ["model", "transfer"]
    assert seen == [
        ("conversations", ("sw", "store", state["runtime"])),
        ("models", ("sw", "store")),
        ("transfers", ("store", "sw", {"engineer@a1b2c3-0001"})),
    ]


def test_a_call_step_is_placed_and_bounded_as_registered() -> None:
    step = CallStep("reap", "agents", lambda tick, get: None)
    assert (step.name, step.group) == ("reap", "agents")
    assert not hasattr(step, "order")
    assert (step.lane, step.budget_s, step.interval_s) == (Lane("tick"), 22.0, 60.0)
    assert (step.needs, step.reads, step.writes) == (frozenset(), frozenset(), frozenset({Domain("actions:reap")}))
    declared = CallStep(
        "reap", "agents", lambda tick, get: None, frozenset({"x"}), frozenset({AGENTS}), frozenset({TASKS})
    )
    assert (declared.needs, declared.reads) == (frozenset({"x"}), frozenset({Domain("agents")}))
    assert declared.writes == frozenset({Domain("tasks"), Domain("actions:reap")})
    assert (PASS, actions_of("probe")) == (Domain("pass"), Domain("actions:probe"))


def test_the_registered_agent_steps_declare_writers_the_registry_accepts() -> None:
    registry.validate()
    assert {domain for step in agents.STEPS for domain in step.writes} == {
        actions_of(step.name) for step in agents.STEPS
    } | {AGENTS, TASKS}
    declared = {step.name: (step.needs, step.reads, step.writes - {actions_of(step.name)}) for step in agents.STEPS}
    assert declared["reap"] == (
        frozenset({"stopped branch", "ledger state", "automated cleanup"}),
        frozenset({AGENTS, Domain("pass:rows")}),
        frozenset({AGENTS, TASKS}),
    )
    assert declared["orphans"] == (
        frozenset({"reap", "drained resume"}),
        frozenset({TASKS, Domain("pass:config"), Domain("pass:rows")}),
        frozenset({TASKS}),
    )


def test_the_tick_module_alone_registers_every_step_its_steps_need() -> None:
    probe = "import scripts.swarm.tick\nfrom scripts.tick import registry\nregistry.validate()\n"
    done = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, check=False, cwd=ROOT)
    assert done.returncode == 0, done.stderr


def test_a_call_step_reads_the_pass_state_and_the_tick_module() -> None:
    seen: list[tuple[Any, Any]] = []

    def call(tick: Any, get: Any) -> list[str]:
        seen.append((tick, get("slug")))
        return ["one", "two"]

    result = CallStep("strays", "agents", call).run(_ctx(_state()))
    assert result == Result((Write(actions_of("strays"), "strays", ["one", "two"]),))
    assert seen == [(tick_module, "sw")]


def test_actions_keeps_only_written_actions_in_step_order() -> None:
    records = (
        StepRecord(
            "a", 0.0, 1.0, result=Result((Write(actions_of("a"), "a", ["x"]), Write(Domain("other"), "a", ["no"])))
        ),
        StepRecord("b", 0.0, 1.0, error="boom"),
        StepRecord(
            "c", 0.0, 1.0, result=Result((Write(actions_of("c"), "c", ["y", "z"]), Write(actions_of("a"), "c", ["no"])))
        ),
    )
    assert actions(records) == ["x", "y", "z"]


def test_a_raising_call_is_recorded_failed_and_the_next_step_still_runs() -> None:
    def boom(tick: Any, get: Any) -> list[str]:
        raise RuntimeError("reap broke")

    pool = (CallStep("reap", "agents", boom), CallStep("strays", "agents", lambda tick, get: ["after"]))
    records = engine.run_group("agents", _ctx(_state()), pool)
    assert [(record.name, record.outcome, record.error) for record in records] == [
        ("reap", engine.FAILED, "builtins.RuntimeError"),
        ("strays", engine.OK, ""),
    ]
    assert actions(records) == ["after"]


def test_the_tick_returns_the_actions_its_group_steps_wrote(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(registry, "registry", registry.Registry())
    registry.register(CallStep("strays", "agents", lambda tick, get: [f"saw {get('slug')} at {get('now_ms')}"]))
    assert tick_module.run_group("agents", slug="sw", now_ms=3) == ["saw sw at 3"]
    assert tick_module.run_group("masters", slug="sw") == []


def test_the_tick_prints_the_actions_of_slow_steps_that_end_after_their_group(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.tick import pool

    monkeypatch.setattr(registry, "registry", registry.Registry())
    registry.register(CallStep("strays", "agents", lambda tick, get: ["critical"]))
    registry.register(CallStep("failed panes", "agents", lambda tick, get: ["slow one", "slow two"], lane=engine.SLOW))
    with pool.running(workers=2):
        assert tick_module.run_group("agents", slug="sw") == ["critical"]
    assert capsys.readouterr().out == "slow one\nslow two\n"


def test_the_tick_prints_each_slow_step_that_failed_after_its_group(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.tick import pool

    def boom(tick: object, get: object) -> list[str]:
        raise RuntimeError("panes broke")

    monkeypatch.setattr(registry, "registry", registry.Registry())
    registry.register(CallStep("failed panes", "agents", boom, lane=engine.SLOW))
    with pool.running(workers=2):
        assert tick_module.run_group("agents", slug="sw") == []
    assert capsys.readouterr().out == "slow lane step failed panes failed: builtins.RuntimeError\n"


def test_the_tick_prints_the_exception_a_held_slow_step_stored(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.tick import pool

    def hold(tick: object, get: Any) -> list[str]:
        get("box")["raised"] = RuntimeError("metrics broke")
        return []

    monkeypatch.setattr(registry, "registry", registry.Registry())
    registry.register(CallStep("failed panes", "agents", hold, lane=engine.SLOW))
    with pool.running(workers=2):
        assert tick_module.run_group("agents", slug="sw", box={}) == []
    assert capsys.readouterr().out == "a slow lane step held RuntimeError('metrics broke')\n"


def test_the_tick_prints_handed_off_records_when_no_box_was_handed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def finish(name: str, ctx: Context, apply: object = None, finished: Any = None) -> tuple[StepRecord, ...]:
        finished((StepRecord("failed panes", 0.1, 1.0),))
        return ()

    monkeypatch.setattr(tick_module.engine, "run_group", finish)
    assert tick_module.run_group("agents", slug="sw") == []
    assert capsys.readouterr().out == ""


REAP_MOVED = (
    "_restore_owner",
    "_drop_remote",
    "_remote_gone_reason",
    "_hive_lost",
    "_retire_ended",
    "_live_names",
    "_observe",
    "_elsewhere",
    "_Reaping",
    "_reap_agent",
    "_lost",
    "_watch_remote",
    "_refusal_due",
    "_free_refused",
    "_free_revoked",
    "_watch_agent",
    "_watch_idle",
    "_stale_nudge",
    "_stuck_on_provider",
    "_free_stuck",
    "_operator_at_pane",
)


@pytest.mark.feature("swarm-tick-agents-reap")
@pytest.mark.parametrize("name", REAP_MOVED)
def test_the_reap_cluster_lives_in_the_agents_step_module_and_tick_reexports_it(name: str) -> None:
    moved = getattr(agent_steps, name)
    assert moved.__module__ == "scripts.tick.steps.agents"
    assert getattr(tick_module, name) is moved


@pytest.mark.feature("swarm-tick-agents-reap")
def test_the_reap_step_declares_its_ports_feature_and_lane() -> None:
    reap = next(step for step in agent_steps.STEPS if step.name == "reap")
    assert reap.effects == frozenset({"ledger", "runtime", "inbox"})
    assert reap.feature == "swarm-tick-agents-reap"
    assert reap.lane == Lane("tick")


@pytest.mark.feature("swarm-tick-agents-reap")
def test_a_moved_reap_helper_reaches_a_patched_tick_seam(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[object, ...]] = []
    monkeypatch.setattr(tick_module, "_watch_idle", lambda *args: seen.append(args) or ["watched"])
    monkeypatch.setattr(tick_module.revoked_seats, "on_revoked", lambda agent: False)
    agent = AgentRecord("engineer@1-1", "eng", "t1")
    assert agent_steps._watch_agent("sw", "store", "ledger", "runtime", {}, agent, 7) == ["watched"]
    assert seen == [("sw", "store", "ledger", "runtime", {}, agent, 7)]
