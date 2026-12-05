"""The track outages tick step records outage recovery for owners from one fixed set of Redis reads per pass."""

import json
from dataclasses import replace
from importlib import import_module
from pathlib import Path
from typing import Any

import pytest

from scripts.hive import auth, scope
from scripts.swarm import fencing, idle, outage, resume
from scripts.swarm.naming import NameRegistry
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from scripts.tick import registry as tick_registry
from tests.helpers.seat import seat_owner
from tests.swarm.test_outage_resume import RecoveringRuntime, rows_of
from tests.swarm.test_tick import tasks

MINUTE = 60_000
NOW = 10 * MINUTE
OUTAGE = [["provider", MINUTE]]
ROUND_TRIPS = 10


@pytest.fixture(autouse=True)
def outage_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keeps outage records in the test folder and reads hive placements as the controller does."""
    monkeypatch.setattr(outage, "HOME", tmp_path)
    monkeypatch.delenv("AGENTIHOOKS_HIVE_ID", raising=False)
    monkeypatch.setenv("SWARM_HOST_PROJECTION_ENABLED", "true")


def _swarm() -> RedisStore:
    import fakeredis

    store = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    store.create(SwarmConfig("sw", "/repo", max_eng=2, max_ci=1))
    return store


def _owners(store: RedisStore, count: int) -> tuple[Any, Any, list[AgentRecord]]:
    """Seats ``count`` working owners on t1 onward, each idle in a live pane, ordered by task."""
    store.update("sw", max_eng=count)
    ledger = tasks(*((f"t{index}", "eng") for index in range(1, count + 1)))
    runtime = RecoveringRuntime()
    for index in range(1, count + 1):
        seat_owner(store, ledger, runtime, f"t{index}", 1_000, conversation_id=f"conversation-{index}")
    store.update("sw", state="paused")
    found = sorted(
        (agent for agent in store.agents("sw") if agent.lane == "eng"), key=lambda agent: int(agent.task[1:])
    )
    for agent in found:
        runtime.statuses[agent.name] = idle.IDLE
    return ledger, runtime, found


def _join(store: RedisStore, member: str, agents: list[AgentRecord]) -> None:
    store.redis.hset(f"{auth.PREFIX}:member:{member}", mapping={"name": member, "ledger": "digest"})
    store.redis.sadd(auth.INDEX, member)
    for agent in agents:
        store.redis.hset(store.key("sw", "hosts"), agent.name, member)


def _record(agent: AgentRecord, generation: int, state: str) -> dict[str, Any]:
    identity = [agent.task, agent.seat, agent.execution_id, agent.generation, generation]
    return {"identity": identity, "episodes": OUTAGE, "attempts": 0, "state": state, "last_at": 0}


def _authority(agent: AgentRecord) -> dict[str, Any]:
    return {
        "state": "active",
        "holder": agent.name,
        "execution_id": agent.execution_id,
        "execution_generation": agent.generation,
        "generation": 1,
        "lease_deadline_ms": 20 * MINUTE,
    }


def _keyspace(redis: Any) -> dict[str, Any]:
    readers = {
        "string": redis.get,
        "hash": redis.hgetall,
        "set": lambda key: sorted(redis.smembers(key)),
        "list": lambda key: redis.lrange(key, 0, -1),
        "zset": lambda key: redis.zrange(key, 0, -1, withscores=True),
        "stream": redis.xrange,
    }
    return {key: readers[redis.type(key)](key) for key in sorted(redis.keys("*"))}


def _fixed_state(store: RedisStore, ended: bool) -> tuple[Any, dict[str, Any], dict[str, Any]]:
    """Six owners covering every recovery outcome, the pass rows, and the recovery records the pass must leave.

    The first owner runs on a joined hive and beat working after the outage; the second beat idle late through its
    old name; the third restarted after the outage with a pending record; the fourth finished its task with a stale
    record; the fifth holds its claim in the fencing claims section; the sixth works in its pane."""
    ledger, runtime, agents = _owners(store, 6)
    placed, renamed, restarted, finished, fenced, working = agents
    _join(store, "m1", [placed])
    idle.beat(store.redis, "sw", placed.name, idle.WORKING, NOW)
    store.redis.set(NameRegistry.key("alias", "legacy-owner"), renamed.name)
    idle.beat(store.redis, "sw", "legacy-owner", idle.IDLE, 9 * MINUTE + MINUTE // 2)
    store.put_agent("sw", replace(restarted, launched_at=NOW))
    restarted = next(agent for agent in store.agents("sw") if agent.name == restarted.name)
    fencing.write(store, "sw", lambda doc: doc["claims"].update({fenced.task: _authority(fenced)}))
    runtime.statuses[working.name] = idle.WORKING
    outage.observe("sw", "provider", ["provider unavailable"], MINUTE)
    if ended:
        outage.observe("sw", "provider", [], 9 * MINUTE)
    rows = rows_of(ledger)
    rows[finished.task]["done"] = True
    pending = _record(restarted, 0, "pending")
    key = store.key("sw", resume.RECOVERY)
    store.redis.hset(key, restarted.name, json.dumps(pending))
    store.redis.hset(key, finished.name, json.dumps(_record(finished, 0, "pending")))
    expected = (
        {
            restarted.name: {**pending, "state": "done"},
            fenced.name: _record(fenced, 1, "pending"),
            working.name: _record(working, 0, "done"),
        }
        if ended
        else {
            renamed.name: _record(renamed, 0, "pending"),
            restarted.name: pending,
            fenced.name: _record(fenced, 1, "pending"),
        }
    )
    return runtime, rows, expected


def _counted(redis: Any, monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Every Redis round trip of ``redis`` from now on: one entry per command and one per pipeline execution."""
    issued: list[Any] = []
    direct = redis.execute_command
    opened = redis.pipeline

    def command(*args: Any, **options: Any) -> Any:
        issued.append(args[0])
        return direct(*args, **options)

    def pipeline(*args: Any, **options: Any) -> Any:
        pipe = opened(*args, **options)
        run = pipe.execute

        def execute(*inner: Any, **more: Any) -> Any:
            issued.append([entry[0][0] for entry in pipe.command_stack])
            return run(*inner, **more)

        monkeypatch.setattr(pipe, "execute", execute)
        return pipe

    monkeypatch.setattr(redis, "execute_command", command)
    monkeypatch.setattr(redis, "pipeline", pipeline)
    return issued


def _unchanged_pass(count: int, monkeypatch: pytest.MonkeyPatch, ended: bool) -> list[Any]:
    """The round trips of a pass over ``count`` hive placed owners whose recovery records the pass leaves as they are:
    idle owners recorded after a closed outage, or owners working through an open one that the pass never records."""
    store = _swarm()
    ledger, runtime, agents = _owners(store, count)
    _join(store, "m1", agents)
    for agent in agents:
        runtime.statuses[agent.name] = idle.IDLE if ended else idle.WORKING
    rows = rows_of(ledger)
    with scope.one_pass():
        resume.track_outages("sw", store, runtime, rows, NOW)
        recorded = store.redis.hgetall(store.key("sw", resume.RECOVERY))
        assert sorted(recorded) == (sorted(agent.name for agent in agents) if ended else [])
        with monkeypatch.context() as counting:
            issued = _counted(store.redis, counting)
            resume.track_outages("sw", store, runtime, rows, NOW)
    assert store.redis.hgetall(store.key("sw", resume.RECOVERY)) == recorded
    return issued


@pytest.mark.feature("swarm-tick-observe-track-outages")
def test_track_outages() -> None:
    """The track outages step runs in the observe group on the listed agents and the pass rows."""
    observe = import_module("scripts.tick.steps.observe")
    found = {step.name: step for step in tick_registry.steps()}["track outages"]
    assert (found.group, found.needs, found.reads) == ("observe", observe.LISTED, observe.ROWS)


@pytest.mark.feature("swarm-tick-observe-track-outages")
@pytest.mark.parametrize("ended", [True, False], ids=["closed outage", "open outage"])
def test_a_pass_writes_only_the_recovery_records_its_owners_need(ended: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    """Over a fixed Redis state the pass changes no key but the recovery hash, which ends as the outcomes require, and
    writes only the recovery records it changes."""
    store = _swarm()
    runtime, rows, expected = _fixed_state(store, ended)
    key = store.key("sw", resume.RECOVERY)
    before = _keyspace(store.redis)
    held = before.pop(key)

    with monkeypatch.context() as counting:
        issued = _counted(store.redis, counting)
        resume.track_outages("sw", store, runtime, rows, NOW)

    after = _keyspace(store.redis)
    recorded = after.pop(key, {})
    assert after == before
    assert {name: json.loads(raw) for name, raw in recorded.items()} == expected
    assert issued.count("HSET") == sum(raw != held.get(name) for name, raw in recorded.items())
    assert issued.count("HDEL") == len(set(held) - set(recorded))


@pytest.mark.feature("swarm-tick-observe-track-outages")
@pytest.mark.parametrize("reader", ["controller", "member"])
def test_batched_heartbeats_read_what_single_reads_return(reader: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """One batched read returns each name's single heartbeat and wait reads: hive placed through the hosts hash or the
    execution record, unplaced, read through an old name, never beaten and unknown."""
    store = _swarm()
    store.redis.hset(f"{auth.PREFIX}:member:m1", mapping={"name": "m1", "ledger": "digest"})
    store.redis.sadd(auth.INDEX, "m1")
    named: dict[str, str] = {}
    for label, hive in (("hosted", "m1"), ("recorded", "m1"), ("local", ""), ("silent", "m1")):
        name = store.next_name("sw", "eng")
        store.start_execution("sw", AgentRecord(name, "eng", label, seat=f"eng-{label}@sw", hive=hive))
        named[label] = name
    store.redis.hdel(store.key("sw", "hosts"), named["recorded"])
    store.redis.set(NameRegistry.key("alias", "legacy-owner"), named["hosted"])
    if reader == "member":
        monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", "m1")
        monkeypatch.setenv("AGENTIHOOKS_SWARM_REDIS_URL", "redis://member.invalid")
        monkeypatch.setenv("AGENTIHOOKS_HIVE_REDIS_URL", "redis://member.invalid")
    for at, label in enumerate(("hosted", "recorded", "local"), start=1):
        idle.beat(store.redis, "sw", named[label], idle.WORKING, at)
    for at, label in enumerate(("hosted", "local"), start=1):
        idle.declare_wait(store.redis, "sw", named[label], 60 * MINUTE, f"checks {label}", at)
    names = [*named.values(), "legacy-owner", "missing-agent"]

    with scope.one_pass():
        single = {name: (idle.heartbeat(store.redis, "sw", name), idle.wait(store.redis, "sw", name)) for name in names}
        batched = idle.heartbeats_and_waits(store.redis, "sw", names)

    assert batched == single
    assert [single[named[label]][0] for label in ("hosted", "recorded", "local")] == [
        {"state": idle.WORKING, "at": at} for at in (1, 2, 3)
    ]
    assert [(single[named[label]][1] or {}).get("reason") for label in ("hosted", "recorded", "local")] == [
        "checks hosted",
        None,
        "checks local",
    ]
    assert single["legacy-owner"] == single[named["hosted"]]
    assert single[named["silent"]] == (None, None) and single["missing-agent"] == (None, None)


@pytest.mark.feature("swarm-tick-observe-track-outages")
@pytest.mark.parametrize("ended", [True, False], ids=["closed outage", "open outage"])
def test_unchanged_owners_take_the_same_round_trips_however_many_work(
    ended: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pass over owners with no changed outage episode, or working through an open outage, makes a fixed few Redis
    round trips at any owner count."""
    outage.observe("sw", "provider", ["provider unavailable"], MINUTE)
    if ended:
        outage.observe("sw", "provider", [], 9 * MINUTE)
    few = _unchanged_pass(2, monkeypatch, ended)
    many = _unchanged_pass(8, monkeypatch, ended)

    assert len(few) == len(many), (few, many)
    assert len(many) <= ROUND_TRIPS, many


@pytest.mark.feature("swarm-tick-observe-track-outages")
@pytest.mark.parametrize(
    ("agent_fields", "row_fields", "expected"),
    [
        ({}, {}, True),
        ({}, {"state": "pr"}, True),
        ({}, {"state": None}, False),
        ({}, {"done": True}, False),
        ({}, {"state": "open"}, False),
        ({}, {"claimed_by": "successor"}, False),
        ({"lane": "master"}, {}, False),
        ({"state": "idle"}, {}, False),
    ],
)
def test_outage_owner_admission_keeps_row_and_agent_guards(
    agent_fields: dict[str, Any], row_fields: dict[str, Any], expected: bool
) -> None:
    agent = replace(AgentRecord("owner", "eng", "t1", state="working"), **agent_fields)
    rows = {agent.task: {"state": "claimed", "claimed_by": agent.name, "done": False, **row_fields}}
    reads = resume.PassReads({}, {agent.task: agent.name}, {}, {})
    assert resume._recovery_owner(agent, rows, NOW, reads) is expected


@pytest.mark.feature("swarm-tick-observe-track-outages")
@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({}, True),
        ({"state": "released"}, False),
        ({"holder": "successor"}, False),
        ({"execution_id": "successor-execution"}, False),
        ({"execution_generation": 3}, False),
        ({"lease_deadline_ms": NOW}, False),
    ],
)
def test_outage_owner_requires_live_matching_authority(fields: dict[str, Any], expected: bool) -> None:
    agent = AgentRecord(
        "owner", "eng", "t1", state="working", execution_id="execution", generation=2, runtime_backend="remote"
    )
    rows = {agent.task: {"state": "claimed", "claimed_by": agent.name}}
    claim = {**_authority(agent), **fields}
    reads = resume.PassReads({agent.task: claim}, {agent.task: agent.name}, {}, {})
    assert resume._recovery_owner(agent, rows, NOW, reads) is expected


@pytest.mark.feature("swarm-tick-observe-track-outages")
@pytest.mark.parametrize(
    ("holder", "occupant", "expected"),
    [
        ("owner", "owner", True),
        ("successor", "owner", False),
        (None, "owner", False),
        ("owner", "successor", False),
        ("owner", None, False),
    ],
)
def test_outage_owner_requires_its_projected_claim_and_seat(
    holder: str | None, occupant: str | None, expected: bool
) -> None:
    agent = AgentRecord("owner", "eng", "t1", state="working", seat="eng-1@sw")
    rows = {agent.task: {"state": "claimed", "claimed_by": agent.name}}
    reads = resume.PassReads({}, {agent.task: holder}, {agent.seat: occupant} if occupant else {}, {})
    assert resume._recovery_owner(agent, rows, NOW, reads) is expected


@pytest.mark.feature("swarm-tick-observe-track-outages")
@pytest.mark.parametrize(
    ("backend", "execution", "expected"),
    [("local", "execution", True), ("remote", "execution", False), ("remote", "", True)],
)
def test_unfenced_recovery_is_limited_to_legacy_or_local_owners(backend: str, execution: str, expected: bool) -> None:
    agent = AgentRecord("owner", "eng", "t1", state="working", execution_id=execution, runtime_backend=backend)
    rows = {agent.task: {"state": "claimed", "claimed_by": agent.name}}
    reads = resume.PassReads({}, {agent.task: agent.name}, {}, {})
    assert resume._recovery_owner(agent, rows, NOW, reads) is expected


@pytest.mark.feature("swarm-tick-observe-track-outages")
def test_empty_heartbeat_and_owner_batches_need_no_redis_read() -> None:
    store = _swarm()
    assert idle.heartbeats_and_waits(None, "sw", []) == {}
    assert scope.host_many(None, "sw", []) == {}
    assert scope.host_many(store.redis, "sw", ["unplaced"]) == {"unplaced": ""}
    reads = resume._pass_reads(store, "sw", [], {}, [])
    assert reads == resume.PassReads({}, {}, {}, {})


@pytest.mark.feature("swarm-tick-observe-track-outages")
@pytest.mark.parametrize("projection", ["true", "false"])
def test_batched_hosts_keep_only_joined_execution_placements(projection: str, monkeypatch: pytest.MonkeyPatch) -> None:
    store = _swarm()
    monkeypatch.setenv("SWARM_HOST_PROJECTION_ENABLED", projection)
    _join(store, "m1", [])
    joined = AgentRecord(store.next_name("sw", "eng"), "eng", "t1", hive="m1")
    unjoined = AgentRecord(store.next_name("sw", "eng"), "eng", "t2", hive="missing-hive")
    for agent in (joined, unjoined):
        store.start_execution("sw", agent)
    with scope.one_pass():
        assert scope.host_many(store.redis, "sw", [joined.name, unjoined.name, "unknown"]) == {
            joined.name: "m1",
            unjoined.name: "",
            "unknown": "",
        }


@pytest.mark.feature("swarm-tick-observe-track-outages")
@pytest.mark.parametrize("state", [idle.IDLE, idle.WORKING])
def test_closed_outage_records_the_single_owners_pane_state(state: str) -> None:
    store = _swarm()
    ledger, runtime, agents = _owners(store, 1)
    agent = agents[0]
    runtime.statuses[agent.name] = state
    outage.observe("sw", "provider", ["unavailable"], MINUTE)
    outage.observe("sw", "provider", [], 9 * MINUTE)
    resume.track_outages("sw", store, runtime, rows_of(ledger), NOW)
    recorded = json.loads(store.redis.hget(store.key("sw", resume.RECOVERY), agent.name))
    assert recorded == _record(agent, 0, "pending" if state == idle.IDLE else "done")


@pytest.mark.feature("swarm-tick-observe-track-outages")
def test_batched_owner_reads_decode_missing_records_and_vacant_seats() -> None:
    store = _swarm()
    agent = AgentRecord("owner", "eng", "t1", seat="eng-1@sw")
    store.redis.set(store.key("sw", "claim", agent.task), agent.name)
    reads = resume._pass_reads(store, "sw", [agent], {}, [agent])
    assert reads.records == {agent.name: {}}
    assert reads.holders == {agent.task: agent.name}
    assert reads.occupants == {agent.seat: ""}
