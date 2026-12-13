from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest

from hooks.context import context_recycle
from scripts.swarm import tick as tick_module
from scripts.swarm.runtime import HerdrRuntime
from scripts.swarm.store import AgentRecord, RedisStore
from scripts.swarm.tick import STARTUP_GRACE_MS, Placed
from scripts.tick.steps import agents as agent_steps
from tests.helpers import store_seed
from tests.helpers.seat import seat_owner
from tests.swarm.profile_fixture import validated
from tests.swarm.test_runtime import _resuming
from tests.swarm.test_tick import FakeLedger, FakeRuntime, tasks


@pytest.fixture
def store():
    import fakeredis

    from scripts.swarm.store import RedisStore, SwarmConfig

    result = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    result.create(SwarmConfig("sw", "/repo", max_eng=1, max_ci=0, compact_limit=600))
    return result


class ResumingRuntime(FakeRuntime):
    def __init__(self):
        super().__init__()
        self.resumed = []

    def resume(self, config, agent, text):
        assert config.slug == "sw"
        assert text == (
            "Your pane ended unexpectedly. Continue your task in this conversation and seat. "
            "Read your task progress and proof and handle your inbox before continuing."
        )
        self.resumed.append(agent)
        self.live.add(agent.name)
        self.conversation_ids["reopened:pane"] = agent.conversation_id
        return Placed("reopened:pane", agent.harness, profile=agent.profile)


def seeded(store: RedisStore, ledger: FakeLedger, runtime: FakeRuntime) -> None:
    """Seats a working engineer on t1 through hub admission on the tick's own hive at 1, then ticks once at 1 so the
    master step seats the master."""
    seat_owner(store, ledger, runtime, "t1", 1)
    tick_module.tick("sw", store, ledger, runtime, 1)


@pytest.mark.parametrize("lane", ["master", "eng"])
@pytest.mark.feature("swarm-dead-resume")
def test_dead_agent_with_room_resumes_its_conversation_and_seat(store, monkeypatch, lane):
    ledger, runtime = tasks(("t1", "eng")), ResumingRuntime()
    seeded(store, ledger, runtime)
    original = next(agent for agent in store.agents("sw") if agent.lane == lane)
    original = replace(original, conversation_id="original-conversation", profile="engineer", idle_ticks=4)
    store.put_agent("sw", original)
    runtime.live.discard(original.name)
    monkeypatch.setattr(context_recycle, "_used", lambda session: 240_000)
    runtime.conversation_ids = {}

    tick_module.tick("sw", store, ledger, runtime, STARTUP_GRACE_MS + 2)

    assert runtime.resumed == [original]
    reopened = next(agent for agent in store.agents("sw") if agent.name == original.name)
    assert reopened.conversation_id == original.conversation_id
    assert reopened.seat == original.seat
    assert reopened.generation == original.generation
    assert reopened.task == original.task
    assert reopened.pane_id == "reopened:pane"
    assert reopened.started_at == original.started_at
    assert reopened.launched_at == STARTUP_GRACE_MS + 2
    assert reopened.idle_ticks == 0
    assert (reopened.account, reopened.model, reopened.effort) == (original.account, original.model, original.effort)
    assert ledger.notes[-1] == f"Resumed {original.name} in its own conversation and seat after its pane ended."
    if lane == "eng":
        assert ledger.rows["t1"]["claimed_by"] == original.name
        assert store.claimant("sw", "t1") == original.name


@pytest.mark.feature("swarm-resumed-agent-grace")
def test_a_resumed_engineer_not_yet_live_keeps_its_start_grace_from_the_resume(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger, runtime = tasks(("t1", "eng")), ResumingRuntime()
    seeded(store, ledger, runtime)
    original = next(agent for agent in store.agents("sw") if agent.lane == "eng")
    store.put_agent("sw", replace(original, conversation_id="original-conversation", profile="engineer"))
    runtime.live.discard(original.name)
    monkeypatch.setattr(context_recycle, "_used", lambda session: 240_000)
    resumed_at = STARTUP_GRACE_MS + 2
    tick_module.tick("sw", store, ledger, runtime, resumed_at)
    assert len(runtime.resumed) == 1
    runtime.live.discard(original.name)
    rows = {task_id: dict(row) for task_id, row in ledger.rows.items()}

    actions = agent_steps._reap("sw", store, ledger, runtime, rows, resumed_at + STARTUP_GRACE_MS)

    assert [action for action in actions if original.name in action] == []
    assert len(runtime.resumed) == 1
    reopened = next(agent for agent in store.agents("sw") if agent.name == original.name)
    assert (reopened.started_at, reopened.launched_at) == (original.started_at, resumed_at)
    assert ledger.rows["t1"]["claimed_by"] == original.name


def test_missing_pane_does_not_erase_a_known_conversation(store):
    ledger, runtime = tasks(("t1", "eng")), FakeRuntime()
    tick_module.tick("sw", store, ledger, runtime, 1)
    original = next(agent for agent in store.agents("sw") if agent.lane == "master")
    store.put_agent("sw", replace(original, conversation_id="known-conversation"))
    runtime.conversation_ids = {}

    tick_module.tick("sw", store, ledger, runtime, 2)

    current = next(agent for agent in store.agents("sw") if agent.name == original.name)
    assert current.conversation_id == "known-conversation"


@pytest.mark.parametrize("lane", ["master", "eng"])
def test_launch_persists_the_native_conversation(tmp_path, monkeypatch, lane):
    output = "status=started\nroute_status=routed\npane_id=original:pane\n"
    runtime = HerdrRuntime(
        home=tmp_path,
        run=lambda argv, **kwargs: SimpleNamespace(returncode=0, stdout=validated(argv, output), stderr=""),
        choose=lambda *_: ("claude", "open"),
    )
    monkeypatch.setattr(runtime, "conversations", lambda: {"original:pane": "native-conversation"})
    from scripts.swarm.store import AgentRecord, SwarmConfig

    config = SwarmConfig("sw", str(tmp_path), max_eng=1, max_ci=0, code="a1b2c3")
    placed = runtime.spawn(config, lane, "agent@a1b2c3-0001", {"id": lane, "title": "Recovery"})
    record = tick_module.placed_record(AgentRecord("agent@a1b2c3-0001", lane, lane), placed)
    assert record.conversation_id == "native-conversation"


def test_resume_placement_carries_the_original_conversation(tmp_path):
    runtime, config, agent, seen = _resuming(tmp_path, "c0ffee")
    placed = runtime.resume(config, agent, "Continue the task")
    record = tick_module.placed_record(agent, placed)
    assert record.conversation_id == "c0ffee"
    assert placed.conversation_id == "c0ffee"


@pytest.mark.parametrize("lane", ["master", "eng"])
@pytest.mark.parametrize("reason", ["handoff", "limit", "failed"])
@pytest.mark.feature("swarm-outage-recovery-hub-admitted")
def test_dead_resume_records_why_a_fresh_agent_is_needed(store, monkeypatch, lane, reason):
    from scripts.swarm import dead_resume
    from scripts.swarm.tick import SpawnError

    ledger, runtime = tasks(("t1", "eng")), ResumingRuntime()
    seeded(store, ledger, runtime)
    agent = next(a for a in store.agents("sw") if a.lane == lane)
    agent = replace(agent, conversation_id="old-conversation", profile="engineer")
    store.put_agent("sw", agent)
    runtime.live.discard(agent.name)
    monkeypatch.setattr(context_recycle, "_used", lambda session: 600_000 if reason == "limit" else 240_000)
    if reason == "handoff":
        store.put_handoff("sw", agent.task, "Submitted handoff")
    if reason == "failed":

        def fail(config, original, text):
            assert original == agent
            raise SpawnError("native resume refused")

        monkeypatch.setattr(runtime, "resume", fail)

    assert dead_resume.reopen("sw", store, ledger, runtime, agent, 10) is False
    explanations = {
        "handoff": "a handoff was submitted",
        "limit": "the conversation reached its compact limit",
        "failed": "resume failed: native resume refused",
    }
    assert ledger.notes[-1] == f"Starting a fresh agent after {agent.name} ended because {explanations[reason]}."
    assert runtime.resumed == []


@pytest.mark.parametrize("lane", ["master", "eng"])
@pytest.mark.feature("swarm-outage-recovery-hub-admitted")
def test_confirmed_dead_process_reaches_resume_before_binding_retirement(store, monkeypatch, lane):
    from scripts.swarm.live_binding import assignment

    ledger, runtime = tasks(("t1", "eng")), ResumingRuntime()
    seeded(store, ledger, runtime)
    agent = next(a for a in store.agents("sw") if a.lane == lane)
    agent = replace(agent, conversation_id="old-conversation", profile="engineer")
    store.put_agent("sw", agent)
    runtime.live.discard(agent.name)

    def bindings(agents):
        return {
            a.name: {**assignment(a), "hooks": True} if a.name in runtime.live else {"process": False} for a in agents
        }

    monkeypatch.setattr(runtime, "bindings", bindings)
    monkeypatch.setattr(context_recycle, "_used", lambda session: 240_000)

    tick_module.tick("sw", store, ledger, runtime, STARTUP_GRACE_MS + 2)

    assert runtime.resumed == [agent]
    assert agent.pane_id not in runtime.closed


@pytest.mark.feature("swarm-dead-resume")
def test_lost_agent_cannot_reopen_a_successors_claim(store, monkeypatch):
    ledger, runtime = tasks(("t1", "eng")), ResumingRuntime()
    seeded(store, ledger, runtime)
    agent = next(a for a in store.agents("sw") if a.lane == "eng")
    agent = replace(agent, conversation_id="old-conversation", profile="engineer")
    store.put_agent("sw", agent)
    rows = {"t1": dict(ledger.rows["t1"])}
    original_resume = runtime.resume

    def resume_and_replace(config, original, text):
        placed = original_resume(config, original, text)
        ledger.rows["t1"].update(claimed_by="successor", claim_generation=99, state="pr")
        return placed

    monkeypatch.setattr(runtime, "resume", resume_and_replace)
    monkeypatch.setattr(context_recycle, "_used", lambda session: 240_000)

    tick_module._lost("sw", store, ledger, runtime, rows, agent, 10)

    assert ledger.rows["t1"]["claimed_by"] == "successor"
    assert ledger.rows["t1"]["claim_generation"] == 99
    assert ledger.rows["t1"]["state"] == "pr"
    assert "reopened:pane" in runtime.closed
    assert all(current.name != agent.name for current in store.agents("sw"))


@pytest.mark.feature("hub-dead-resume")
def test_the_resume_gate_admits_an_owner_and_refuses_after_a_handoff(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.swarm import dead_resume

    ledger, runtime = tasks(("t1", "eng")), ResumingRuntime()
    seeded(store, ledger, runtime)
    agent = replace(next(a for a in store.agents("sw") if a.lane == "eng"), conversation_id="conversation")
    store.put_agent("sw", agent)
    monkeypatch.setattr(context_recycle, "_used", lambda session: 240_000)
    assert dead_resume.resumable(store, "sw", agent, ledger) is True
    monkeypatch.setattr(store, "handoff", lambda slug, task: "handed off")
    assert dead_resume.resumable(store, "sw", agent, ledger) is False


def test_resumed_agent_keeps_the_runtime_model_and_route(store, monkeypatch):
    from scripts.swarm import dead_resume

    ledger, runtime = tasks(("t1", "eng")), ResumingRuntime()
    seeded(store, ledger, runtime)
    agent = next(a for a in store.agents("sw") if a.lane == "master")
    agent = store.start_execution(
        "sw",
        replace(
            agent,
            conversation_id="old-conversation",
            profile="engineer",
            idle_ticks=4,
            profile_decision={"retained": True, "shared": "old"},
        ),
    )
    store.put_agent("sw", agent)
    original_resume = runtime.resume
    remote = {"enabled": True, "name": "master"}
    timings = {"launched_at": 8, "returned_at": 9}

    def resume_on_login(config, original, text):
        return replace(
            original_resume(config, original, text),
            account="new-account",
            profile="restored-profile",
            model="resolved-model",
            effort="high",
            model_source="recorded",
            route_kind="interactive",
            remote_control=remote,
            desired_route_kind="interactive",
            profile_decision={"reported": True, "shared": "new"},
            launch_timings=timings,
            launched_at=8,
        )

    def used(session):
        assert session == "old-conversation"
        return 240_000

    monkeypatch.setattr(runtime, "resume", resume_on_login)
    monkeypatch.setattr(context_recycle, "_used", used)

    assert dead_resume.reopen("sw", store, ledger, runtime, agent, 10)
    current = next(a for a in store.agents("sw") if a.name == agent.name)
    assert (current.model, current.effort, current.model_source) == ("resolved-model", "high", "recorded")
    assert current.route_kind == current.desired_route_kind == "interactive"
    assert current.remote_control == remote
    assert current.conversation_id == "old-conversation"
    assert current.account == "new-account"
    assert current.profile == "restored-profile"
    assert current.profile_decision == {"retained": True, "reported": True, "shared": "new"}
    assert current.launch_timings == timings
    assert current.started_at == agent.started_at
    assert current.launched_at == 8
    assert current.idle_ticks == 0
    assert store.names.entry(agent.name)["session_id"] == "old-conversation"


def test_dead_master_recovers_after_a_peers_binding_mismatch(store, monkeypatch):
    from scripts.swarm.live_binding import assignment

    ledger, runtime = tasks(("t1", "eng")), ResumingRuntime()
    seeded(store, ledger, runtime)
    master = next(agent for agent in store.agents("sw") if agent.lane == "master")
    master = replace(master, conversation_id="master-conversation", profile="engineer")
    store.put_agent("sw", master)
    runtime.live.discard(master.name)

    def bindings(agents):
        return {
            agent.name: {**assignment(agent), "hooks": False} if agent.name in runtime.live else {"process": False}
            for agent in agents
        }

    monkeypatch.setattr(runtime, "bindings", bindings)
    monkeypatch.setattr(context_recycle, "_used", lambda session: 240_000)

    tick_module.tick("sw", store, ledger, runtime, STARTUP_GRACE_MS + 2)

    assert runtime.resumed == [master]
    assert "engineer@a1b2c3-0001" in runtime.killed


def prepared_recovery(store: RedisStore) -> tuple[FakeLedger, ResumingRuntime, AgentRecord]:
    """Seeds an engineer on t1 through ``seeded`` with a known conversation, then drops it from the live set."""
    ledger, runtime = tasks(("t1", "eng")), ResumingRuntime()
    seeded(store, ledger, runtime)
    agent = next(agent for agent in store.agents("sw") if agent.lane == "eng")
    agent = replace(agent, conversation_id="original-conversation", profile="engineer")
    store.put_agent("sw", agent)
    runtime.live.discard(agent.name)
    return ledger, runtime, agent


def test_recorded_legacy_recovery_keeps_telemetry_attributed(store, monkeypatch):
    from dataclasses import asdict

    from scripts.doctor import registry, traces
    from scripts.swarm import dead_resume
    from scripts.swarm.store import AgentRecord

    task = "doc-c688728d8ef70155"
    ledger, runtime = tasks((task, "eng")), ResumingRuntime()
    agent = AgentRecord(
        name="engineer@323133-2021",
        lane="eng",
        task=task,
        pane_id="w4V:pEC",
        harness="claude",
        started_at=1792395207377,
        launched_at=1792395275330,
        seat="eng-1@rig-grade-swarm",
        conversation_id="9a2f0f72-e3c7-4613-9dde-637079237333",
        profile="documentation",
    )
    ledger.rows[task].update(state="claimed", claimed_by=agent.name)
    store.put_agent("sw", agent)
    store.seats.occupy(agent.seat, agent.name, agent.started_at)
    monkeypatch.setattr(context_recycle, "_used", lambda session: 240_000)

    assert dead_resume.reopen("sw", store, ledger, runtime, agent, 1792397325121)

    [recovered] = store.agents("sw")
    [binding] = registry.bindings([asdict(recovered)])
    binding.update(
        read=True,
        local=None,
        remote={"observations": 1},
        traces=[
            {
                "id": "ea8dca04fa7bb6b6ff79e6b6fb8152a4",
                "session_id": "9a2f0f72-e3c7-4613-9dde-637079237333",
                "life": "engineer@323133-2021#1792395207377",
                "seat": "eng-1@rig-grade-swarm",
                "task": "doc-c688728d8ef70155",
                "harness": "claude",
                "profile": "documentation",
            }
        ],
    )
    record = {"now_ms": 1792398922072, "active": [binding]}
    assert binding["life"] == "engineer@323133-2021#1792395207377"
    assert traces.active(record, traces.Limits()) == []
    binding.update(life="engineer@323133-2021#1792397325121", started_at=1792397325121)
    [finding] = traces.active(record, traces.Limits())
    assert finding.id == (
        "telemetry-misattributed/engineer@323133-2021.1792397325121.life=engineer@323133-2021#1792395207377"
    )
    assert finding.measure == 1


@pytest.mark.feature("swarm-outage-recovery-hub-admitted")
def test_a_fresh_conversation_starts_a_new_life(store: RedisStore) -> None:
    ledger, runtime, original = prepared_recovery(store)
    original = replace(original, conversation_id="")
    store.put_agent("sw", original)

    tick_module.tick("sw", store, ledger, runtime, STARTUP_GRACE_MS + 2)
    seat_owner(store, ledger, runtime, "t1", STARTUP_GRACE_MS + 2)

    fresh = next(agent for agent in store.agents("sw") if agent.lane == "eng")
    assert runtime.resumed == []
    assert fresh.name != original.name
    assert fresh.started_at == STARTUP_GRACE_MS + 2
    assert fresh.started_at != original.started_at


@pytest.mark.feature("swarm-outage-recovery-hub-admitted")
def test_dead_retiring_agent_retries_retirement(store, monkeypatch):
    from scripts.swarm.live_binding import assignment

    ledger, runtime, agent = prepared_recovery(store)
    agent = replace(agent, state="retiring")
    store.put_agent("sw", agent)

    def bindings(agents):
        return {
            a.name: {**assignment(a), "hooks": True} if a.name in runtime.live else {"process": False} for a in agents
        }

    monkeypatch.setattr(runtime, "bindings", bindings)

    actions = tick_module.tick("sw", store, ledger, runtime, STARTUP_GRACE_MS + 2)

    assert agent.pane_id in runtime.closed
    assert agent.name not in {row.name for row in store.agents("sw")}
    assert runtime.resumed == []
    assert any(action.startswith(f"retired {agent.name} after mismatched process") for action in actions)


@pytest.mark.parametrize("control", ["stopped", "stopping", "record", "seat", "owner", "state", "claim"])
@pytest.mark.feature("swarm-outage-recovery-hub-admitted")
def test_recovery_refuses_a_stopped_swarm_or_stale_ownership(store, monkeypatch, control):
    from scripts.swarm import dead_resume

    ledger, runtime, agent = prepared_recovery(store)
    if control in {"stopped", "stopping"}:
        store.update("sw", state=control)
    elif control == "record":
        store.drop_agent("sw", agent.name)
    elif control == "seat":
        store.seats.occupy(agent.seat, store.next_name("sw", "eng", 2), 2)
    elif control == "owner":
        ledger.rows["t1"]["claimed_by"] = "successor"
    elif control == "state":
        ledger.rows["t1"]["state"] = "done"
    else:
        store.release("sw", "t1", agent.name)
        assert store.claim("sw", "t1", "successor", 100_000)
    monkeypatch.setattr(context_recycle, "_used", lambda session: 240_000)
    notes = list(ledger.notes)

    assert dead_resume.reopen("sw", store, ledger, runtime, agent, 10) is False
    assert runtime.resumed == []
    assert ledger.notes == notes


@pytest.mark.feature("swarm-outage-recovery-hub-admitted")
def test_dead_resume_keeps_a_pull_request_claim_and_checks_ledger_identity(store, monkeypatch):
    from scripts.swarm import dead_resume

    ledger, runtime, agent = prepared_recovery(store)
    ledger.rows["t1"]["state"] = "pr"
    original_task = ledger.task

    def task(slug, task_id):
        assert slug == "sw"
        assert task_id == "t1"
        return original_task(slug, task_id)

    monkeypatch.setattr(ledger, "task", task)
    monkeypatch.setattr(context_recycle, "_used", lambda session: 240_000)

    assert dead_resume.reopen("sw", store, ledger, runtime, agent, 10)
    assert ledger.rows["t1"]["state"] == "pr"
    assert ledger.rows["t1"]["claimed_by"] == agent.name


@pytest.mark.parametrize("compact_limit,expected", [(0, "the conversation reached its compact limit"), (700, "")])
@pytest.mark.feature("swarm-outage-recovery-hub-admitted")
def test_recovery_uses_the_configured_compact_limit_or_default(store, monkeypatch, compact_limit, expected):
    from scripts.swarm import dead_resume

    ledger, runtime, agent = prepared_recovery(store)
    store.update("sw", compact_limit=compact_limit)
    monkeypatch.setattr(context_recycle, "COMPACT_LIMIT", 600)

    def used(session):
        assert session == "original-conversation"
        return 650_000

    monkeypatch.setattr(context_recycle, "_used", used)

    assert dead_resume._reason(store, "sw", agent) == expected


@pytest.mark.feature("swarm-outage-recovery-hub-admitted")
def test_missing_conversation_records_the_exact_resume_failure(store):
    from scripts.swarm import dead_resume

    ledger, runtime, agent = prepared_recovery(store)
    agent = replace(agent, conversation_id="")
    store.put_agent("sw", agent)

    assert dead_resume.reopen("sw", store, ledger, runtime, agent, 10) is False
    assert ledger.notes[-1] == (
        f"Starting a fresh agent after {agent.name} ended because "
        "resume failed because no conversation id was recorded."
    )


def test_resume_preserves_the_id_when_native_discovery_arrives_after_launch(tmp_path, monkeypatch):
    runtime, config, agent, seen = _resuming(tmp_path, "c0ffee")
    observations = iter([{}, {"w2:p9": "c0ffee"}])
    monkeypatch.setattr(runtime, "conversations", lambda: next(observations))

    placed = runtime.resume(config, agent, "Continue the task")

    assert placed.conversation_id == "c0ffee"


@pytest.mark.feature("swarm-outage-recovery-hub-admitted")
def test_recovery_renews_its_claim_for_the_tick_lease(store, monkeypatch):
    from scripts.swarm import dead_resume
    from scripts.swarm.tick import LEASE_MS

    ledger, runtime, agent = prepared_recovery(store)
    original_claim = store.ensure_claim

    def claim(slug, current, lease_ms):
        assert (slug, current, lease_ms) == ("sw", agent, LEASE_MS)
        return original_claim(slug, current, lease_ms)

    monkeypatch.setattr(store, "ensure_claim", claim)
    monkeypatch.setattr(context_recycle, "_used", lambda session: 240_000)

    assert dead_resume.reopen("sw", store, ledger, runtime, agent, 10)
    assert 0 < store.redis.pttl(store.key("sw", "claim", "t1")) <= LEASE_MS


@pytest.mark.parametrize(
    "state,fact,live,expected",
    [
        ("retiring", "missing", False, False),
        ("retiring", "dead", False, False),
        ("working", "missing", False, True),
        ("working", "reported", False, False),
        ("working", "dead", False, True),
        ("working", "dead", True, False),
    ],
)
@pytest.mark.feature("swarm-outage-recovery-hub-admitted")
def test_binding_deferral_keeps_retiring_and_reported_agents_in_verification(store, state, fact, live, expected):
    from scripts.swarm import dead_resume

    ledger, runtime, agent = prepared_recovery(store)
    agent = replace(agent, state=state)
    facts = {} if fact == "missing" else {agent.name: {"process": fact != "dead"}}
    names = {agent.name} if live else set()

    assert dead_resume.skip_binding(agent, facts, names) is expected


@pytest.mark.feature("swarm-outage-recovery-hub-admitted")
def test_a_legacy_lost_claim_without_a_generation_reopens(store):
    ledger, runtime, agent = prepared_recovery(store)
    ledger.rows["t1"].pop("claim_generation")
    rows = {"t1": dict(ledger.rows["t1"])}

    assert tick_module._drop("sw", store, ledger, rows, agent) == ", task t1 reopened"
    assert ledger.rows["t1"]["state"] == "open"
    assert ledger.rows["t1"]["claimed_by"] == ""


@pytest.mark.feature("swarm-outage-recovery-hub-admitted")
def test_a_tick_drop_refunds_the_life_of_a_claim_it_still_holds(store):
    ledger, runtime, agent = prepared_recovery(store)
    rows = {"t1": dict(ledger.rows["t1"])}
    lives = store.claims("sw", "t1")

    assert tick_module._drop("sw", store, ledger, rows, agent, refund=True) == ", task t1 reopened"
    assert store.claims("sw", "t1") == lives - 1


@pytest.mark.feature("swarm-outage-recovery-hub-admitted")
def test_a_tick_drop_after_the_hub_settled_the_claim_leaves_the_life_count_alone(store):
    ledger, runtime, agent = prepared_recovery(store)
    rows = {"t1": dict(ledger.rows["t1"])}
    store_seed.count_claim(store, "sw", "t1")
    lives = store.claims("sw", "t1")
    ledger.update_task("sw", "t1", {"state": "open", "claimed_by": ""})
    store.redis.hincrby(store.key("sw", "started-lives"), "t1", -1)

    tick_module._drop("sw", store, ledger, rows, agent, refund=True)

    assert store.claims("sw", "t1") == lives - 1
    assert ledger.rows["t1"]["claimed_by"] == ""


@pytest.mark.parametrize("live", [{"claimed_by": "engineer@other-0001"}, {"claim_generation": 7}, {"state": "done"}])
@pytest.mark.feature("swarm-outage-recovery-hub-admitted")
def test_a_tick_drop_refunds_nothing_when_one_claim_field_moved(store, live):
    ledger, runtime, agent = prepared_recovery(store)
    rows = {"t1": dict(ledger.rows["t1"])}
    store_seed.count_claim(store, "sw", "t1")
    lives = store.claims("sw", "t1")
    ledger.rows["t1"].update(live)

    tick_module._drop("sw", store, ledger, rows, agent, refund=True)

    assert store.claims("sw", "t1") == lives


@pytest.mark.feature("swarm-outage-recovery-hub-admitted")
def test_a_tick_drop_refunds_a_legacy_claim_without_a_generation(store):
    ledger, runtime, agent = prepared_recovery(store)
    ledger.rows["t1"].pop("claim_generation")
    rows = {"t1": dict(ledger.rows["t1"])}
    lives = store.claims("sw", "t1")

    assert tick_module._drop("sw", store, ledger, rows, agent, refund=True) == ", task t1 reopened"
    assert store.claims("sw", "t1") == lives - 1


@pytest.mark.feature("swarm-outage-recovery-hub-admitted")
def test_a_tick_drop_refunds_nothing_when_the_live_task_is_gone(store):
    ledger, runtime, agent = prepared_recovery(store)
    rows = {"t1": dict(ledger.rows["t1"])}
    lives = store.claims("sw", "t1")
    read = []
    ledger.task = lambda slug, task_id: read.append((slug, task_id))

    tick_module._drop("sw", store, ledger, rows, agent, refund=True)

    assert store.claims("sw", "t1") == lives
    assert read == [("sw", "t1")]


@pytest.mark.feature("swarm-outage-recovery-hub-admitted")
def test_a_tick_drop_refunds_nothing_when_the_hub_settles_after_the_live_task_read(store):
    ledger, runtime, agent = prepared_recovery(store)
    rows = {"t1": dict(ledger.rows["t1"])}
    store_seed.count_claim(store, "sw", "t1")
    lives = store.claims("sw", "t1")
    read = ledger.task

    def settled_after_read(slug, task_id):
        row = dict(read(slug, task_id))
        assert store.release(slug, task_id, agent.name)
        ledger.update_task(slug, task_id, {"state": "open", "claimed_by": ""})
        return row

    ledger.task = settled_after_read

    tick_module._drop("sw", store, ledger, rows, agent, refund=True)

    assert store.claims("sw", "t1") == lives


@pytest.mark.feature("swarm-outage-recovery-hub-admitted")
def test_reap_reports_every_lost_engineer_in_the_pass(store):
    store.update("sw", max_eng=2)
    ledger, runtime = tasks(("t1", "eng"), ("t2", "eng")), ResumingRuntime()
    for task in ("t1", "t2"):
        seat_owner(store, ledger, runtime, task, 1)
    engineers = [agent for agent in store.agents("sw") if agent.lane == "eng"]
    for agent in engineers:
        runtime.live.discard(agent.name)
    rows = {task_id: dict(row) for task_id, row in ledger.rows.items()}

    actions = agent_steps._reap("sw", store, ledger, runtime, rows, STARTUP_GRACE_MS + 2)

    assert actions == [f"lost {agent.name}, task {agent.task} reopened" for agent in engineers]
    assert len(engineers) == 2


@pytest.mark.feature("swarm-dead-resume")
def test_a_deliberately_terminated_engineer_is_not_resumed_and_its_task_reopens(store, monkeypatch):
    from scripts.swarm import deliberate_exit

    ledger, runtime = tasks(("t1", "eng")), ResumingRuntime()
    seeded(store, ledger, runtime)
    agent = next(a for a in store.agents("sw") if a.lane == "eng")
    store.put_agent("sw", replace(agent, conversation_id="original-conversation", profile="engineer"))
    monkeypatch.setattr(context_recycle, "_used", lambda session: 240_000)
    monkeypatch.setattr(tick_module.reaper, "scratch_homes", lambda slug, task: [f"{slug}/{task}"])
    claims = store.claims("sw", "t1")
    deliberate_exit.record(store, "sw", agent.name, 5)
    runtime.live.discard(agent.name)
    rows = {task_id: dict(row) for task_id, row in ledger.rows.items()}

    actions = agent_steps._reap("sw", store, ledger, runtime, rows, STARTUP_GRACE_MS + 2)

    assert actions == [f"retired {agent.name} after a deliberate terminate, task t1 reopened"]
    assert runtime.homes[agent.name] == ["sw/t1"]
    assert runtime.resumed == []
    assert agent.name not in {a.name for a in store.agents("sw")}
    assert ledger.rows["t1"]["state"] == "open"
    assert ledger.rows["t1"]["claimed_by"] == ""
    assert store.claims("sw", "t1") == claims - 1
    assert deliberate_exit.recorded(store, "sw", agent.name) is False


def _dying_engineer(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, lane: str = "eng"
) -> tuple[Any, ResumingRuntime, AgentRecord]:
    ledger, runtime = tasks(("t1", "eng")), ResumingRuntime()
    seeded(store, ledger, runtime)
    agent = next(a for a in store.agents("sw") if a.lane == lane)
    store.put_agent("sw", replace(agent, conversation_id="original-conversation", profile="engineer"))
    monkeypatch.setattr(context_recycle, "_used", lambda session: 240_000)
    monkeypatch.setattr(tick_module.reaper, "scratch_homes", lambda slug, task: [])
    return ledger, runtime, agent


def _die_and_reap(store: RedisStore, ledger: Any, runtime: ResumingRuntime, name: str, at: int) -> list[str]:
    runtime.live.discard(name)
    rows = {task_id: dict(row) for task_id, row in ledger.rows.items()}
    return [action for action in agent_steps._reap("sw", store, ledger, runtime, rows, at) if name in action]


RESUME_STEP = STARTUP_GRACE_MS + 2


@pytest.mark.feature("swarm-dead-resume-cap")
def test_an_engineer_that_dies_after_each_resume_retires_at_the_cap_and_its_task_reopens(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger, runtime, agent = _dying_engineer(store, monkeypatch)

    passes = [_die_and_reap(store, ledger, runtime, agent.name, (n + 1) * RESUME_STEP) for n in range(4)]

    assert passes == [[f"resumed {agent.name}"]] * 3 + [[f"lost {agent.name}, task t1 reopened"]]
    assert len(runtime.resumed) == 3
    assert (
        f"Starting a fresh agent after {agent.name} ended because it ended again after each of its last 3 resumes."
        in ledger.notes
    )
    assert agent.name not in {a.name for a in store.agents("sw")}
    assert (ledger.rows["t1"]["state"], ledger.rows["t1"]["claimed_by"]) == ("open", "")
    handoff = store.handoff("sw", "t1")
    assert f"{agent.name} ended again after each of its last 3 resumes" in handoff
    assert handoff.rstrip().endswith("<!-- handoff complete -->")
    assert (store.handoff_envelope("sw", "t1") or {}).get("agent") == agent.name


@pytest.mark.feature("swarm-dead-resume-cap")
def test_a_resume_that_comes_up_healthy_resets_the_attempt_count(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.swarm import idle

    ledger, runtime, agent = _dying_engineer(store, monkeypatch)
    first = [_die_and_reap(store, ledger, runtime, agent.name, (n + 1) * RESUME_STEP) for n in range(3)]
    idle.beat(store.redis, "sw", agent.name, idle.WORKING, 3 * RESUME_STEP + STARTUP_GRACE_MS + 1)

    later = [_die_and_reap(store, ledger, runtime, agent.name, (n + 4) * RESUME_STEP) for n in range(4)]

    assert first == [[f"resumed {agent.name}"]] * 3
    assert later == [[f"resumed {agent.name}"]] * 3 + [[f"lost {agent.name}, task t1 reopened"]]
    assert len(runtime.resumed) == 6


@pytest.mark.feature("swarm-dead-resume-cap")
def test_a_master_that_dies_after_each_resume_is_never_capped(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger, runtime, master = _dying_engineer(store, monkeypatch, lane="master")

    passes = [_die_and_reap(store, ledger, runtime, master.name, (n + 1) * RESUME_STEP) for n in range(4)]

    assert passes == [[f"resumed {master.name}"]] * 4
    assert store.handoff("sw", master.task) == ""


@pytest.mark.feature("swarm-dead-resume-cap")
def test_resumes_during_an_outage_or_a_reboot_do_not_count_toward_the_cap(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.swarm import dead_resume, outage

    ledger, runtime, agent = _dying_engineer(store, monkeypatch)
    outage.mark_pane(store, "sw", agent.name, "provider overloaded", RESUME_STEP)
    held = [_die_and_reap(store, ledger, runtime, agent.name, (n + 1) * RESUME_STEP) for n in range(4)]
    outage.clear_pane(store, "sw", agent.name)
    current = next(a for a in store.agents("sw") if a.name == agent.name)
    reopening: Any = runtime
    rebooted = [dead_resume.reopen("sw", store, ledger, reopening, current, 5 * RESUME_STEP)]

    assert held == [[f"resumed {agent.name}"]] * 4
    assert rebooted == [True]
    assert dead_resume.failed_resumes(store, "sw", agent) == 0


@pytest.mark.feature("swarm-dead-resume-cap")
def test_the_cap_records_its_count_key_boundary_and_recovery_handoff_exactly(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    from scripts.handoff import transfers
    from scripts.swarm import dead_resume, idle
    from scripts.swarm_ledger.ledger_workspace import folder

    ledger, runtime, agent = _dying_engineer(store, monkeypatch)
    _die_and_reap(store, ledger, runtime, agent.name, RESUME_STEP)
    key = store.key("sw", "dead-resumes", agent.name)
    assert json.loads(store.redis.get(key)) == {"count": 1, "at": RESUME_STEP}
    assert 0 < store.redis.ttl(key) <= idle.BEAT_TTL_S
    idle.beat(store.redis, "sw", agent.name, idle.WORKING, RESUME_STEP + STARTUP_GRACE_MS)
    assert dead_resume.failed_resumes(store, "sw", agent) == 1
    for n in range(1, 4):
        _die_and_reap(store, ledger, runtime, agent.name, (n + 1) * RESUME_STEP)

    expected = dead_resume.CAPPED_HANDOFF.format(task="t1", name=agent.name, attempts=3, folder=folder("sw", "t1"))
    assert store.handoff("sw", "t1") == expected
    assert store.handoff_seat("sw", "t1") == agent.seat != ""
    rows = [(row["reason"], row["handoff"], row["at"]) for row in transfers.list_transfers(store, "sw")]
    envelope = store.handoff_envelope("sw", "t1") or {}
    assert rows == [(envelope["reason"], expected, 4 * RESUME_STEP)]


@pytest.mark.feature("swarm-outage-recovery-hub-admitted")
def test_a_deliberate_exit_overrides_a_pending_outage_recovery(store):
    import json

    from scripts.swarm import deliberate_exit, fencing, resume

    ledger, runtime, agent = prepared_recovery(store)
    identity = resume._recovery_identity(agent, fencing.read_claims(store, "sw"))
    record = {"state": "pending", "attempts": 0, "identity": identity, "last_at": 0}
    store.redis.hset(store.key("sw", resume.RECOVERY), agent.name, json.dumps(record))
    assert resume.recovery_pending(store, "sw", agent) is True
    deliberate_exit.record(store, "sw", agent.name, 5)
    rows = {task_id: dict(row) for task_id, row in ledger.rows.items()}

    assert resume.recovery_pending(store, "sw", agent) is False
    assert resume.recover_outages("sw", store, ledger, runtime, rows, STARTUP_GRACE_MS + 2) == []
    actions = agent_steps._reap("sw", store, ledger, runtime, rows, STARTUP_GRACE_MS + 2)

    assert actions == [f"retired {agent.name} after a deliberate terminate, task t1 reopened"]
    assert runtime.resumed == []
    assert ledger.rows["t1"]["state"] == "open"


def test_a_deliberate_exit_is_kept_per_swarm_and_agent_until_taken(store):
    from scripts.swarm import deliberate_exit

    deliberate_exit.record(store, "sw", "eng@a-1", 7)

    assert deliberate_exit.recorded(store, "sw", "eng@a-1") is True
    assert deliberate_exit.recorded(store, "sw", "eng@a-2") is False
    assert deliberate_exit.recorded(store, "other", "eng@a-1") is False
    assert store.redis.hget(store.key("sw", "deliberate-exits"), "eng@a-1") == "7"
    assert deliberate_exit.take(store, "sw", "eng@a-1") is True
    assert deliberate_exit.take(store, "sw", "eng@a-1") is False
    assert deliberate_exit.recorded(store, "sw", "eng@a-1") is False


@pytest.mark.feature("slave-seat-tick-lifecycle")
def test_owns_resumes_a_slave_seat_the_same_as_a_master(store) -> None:
    from scripts.swarm import dead_resume

    agent = AgentRecord("sw-slave-1", "slave", "slave", seat="slave@sw", state="working")
    store.put_agent("sw", agent)
    store.seats.occupy("slave@sw", "sw-slave-1", at=1)

    assert dead_resume._owns(store, "sw", agent, object()) is True
