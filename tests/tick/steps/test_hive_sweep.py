"""The hive sweep tick step drains and removes quiet ephemeral hives, and quiet lasting hives raise one finding."""

from dataclasses import replace
from importlib import import_module

import pytest

from scripts.hive import hive_state, purge, registry, sweep
from scripts.swarm.health import quiet_hives
from scripts.swarm.keyspace import ROOT
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from scripts.tick import registry as tick_registry

NOW_MS = 1_800_000_000_000
QUIET_AT = NOW_MS - registry.QUIET_MS - 1


@pytest.fixture
def store() -> RedisStore:
    """A swarm store on a fake Redis holding one swarm."""
    import fakeredis

    result = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    result.create(SwarmConfig("sw", "/repo", 1, 1))
    return result


def _hive(store: RedisStore, hive: str, ephemeral: str, beat: int, ui: str = "no") -> None:
    registry.update(store.redis, hive, [f"ephemeral={ephemeral}", f"ui={ui}"])
    registry.beat(store.redis, hive, {"heartbeat_at": beat})
    store.redis.set(f"{registry.key(hive)}:sessions", "{}")


@pytest.mark.feature("hive-quiet-sweep")
def test_hive_sweep() -> None:
    """The hive sweep step registers in group wrapper health on the slow lane with its feature and ports."""
    import_module("scripts.tick.steps.host")
    found = {step.name: step for step in tick_registry.steps()}["hive sweep"]
    assert (found.group, found.lane, found.feature, found.effects) == (
        "wrapper health",
        "slow",
        "hive-quiet-sweep",
        frozenset({"coordination"}),
    )


@pytest.mark.feature("hive-quiet-sweep")
def test_a_quiet_ephemeral_hive_is_drained_and_removed_after_the_window(store: RedisStore) -> None:
    """Only the ephemeral hive quiet past the window loses its records; fresh, lasting and interface hives stay."""
    _hive(store, "proof", "yes", QUIET_AT)
    _hive(store, "fresh", "yes", NOW_MS - registry.QUIET_MS)
    _hive(store, "lasting", "no", QUIET_AT)
    _hive(store, "desk", "yes", QUIET_AT, ui="yes")
    lines = sweep.sweep(store, NOW_MS)
    assert lines[0] == "drained quiet ephemeral hive proof"
    assert lines[1].startswith("deleted ") and lines[1].endswith(" registry records of proof")
    assert registry.show(store.redis, "proof") is None
    assert not store.redis.exists(f"{registry.key('proof')}:sessions")
    assert sorted(hive["id"] for hive in registry.hives(store.redis)) == ["desk", "fresh", "lasting"]
    assert sweep.sweep(store, NOW_MS) == []


@pytest.mark.feature("hive-quiet-sweep")
def test_a_quiet_ephemeral_hive_with_a_running_agent_record_is_drained_and_kept(store: RedisStore) -> None:
    """The sweep marks the hive draining with its owner and reason, then removes it once its agents end."""
    _hive(store, "proof", "yes", QUIET_AT)
    agent = AgentRecord(store.next_name("sw", "eng"), "eng", "t1", seat="eng-1@sw", hive="proof", state="working")
    agent = store.start_execution("sw", agent)
    assert sweep.sweep(store, NOW_MS) == [
        "drained quiet ephemeral hive proof",
        "kept quiet hive proof while 1 agent records still run on it",
    ]
    held = registry.show(store.redis, "proof")
    assert held is not None and held["draining"] == "yes"
    assert (held["drains"][-1]["owner"], held["drains"][-1]["reason"]) == (sweep.OWNER, sweep.REASON)
    store.put_agent("sw", replace(agent, state="ended"))
    assert sweep.sweep(store, NOW_MS)[-1].endswith(" registry records of proof")
    assert registry.show(store.redis, "proof") is None


@pytest.mark.feature("hive-quiet-sweep")
def test_a_kept_hive_does_not_stop_the_sweep_and_a_draining_hive_is_not_drained_again(store: RedisStore) -> None:
    """A hive kept for its agents leaves later hives to the sweep, and one already draining gains no drain entry."""
    _hive(store, "a-kept", "yes", QUIET_AT)
    _hive(store, "b-draining", "yes", QUIET_AT)
    registry.update(store.redis, "b-draining", ["draining=yes"], drain=registry.Drain("operator", "release"))
    store.start_execution(
        "sw",
        AgentRecord(store.next_name("sw", "eng"), "eng", "t1", seat="eng-1@sw", hive="a-kept", state="working"),
    )
    lines = sweep.sweep(store, NOW_MS)
    assert lines[:2] == [
        "drained quiet ephemeral hive a-kept",
        "kept quiet hive a-kept while 1 agent records still run on it",
    ]
    assert len(lines) == 3 and lines[2].endswith(" registry records of b-draining")
    assert registry.show(store.redis, "b-draining") is None


@pytest.mark.feature("hive-quiet-sweep")
def test_the_sweep_reads_only_the_state_index_and_skips_ids_without_a_record(store: RedisStore) -> None:
    """With no state index the sweep finds nothing, and an indexed id with no record is passed over."""
    assert sweep.indexed(store.redis) == []
    assert sweep.sweep(store, NOW_MS) == []
    hive_state.indexed(store.redis, "orphan", True)
    _hive(store, "proof", "yes", QUIET_AT)
    assert sweep.indexed(store.redis) == ["orphan", "proof"]
    assert sweep.sweep(store, NOW_MS)[0] == "drained quiet ephemeral hive proof"
    assert sweep.indexed(store.redis) == ["orphan"]


@pytest.mark.feature("hive-quiet-sweep")
def test_a_quiet_lasting_hive_raises_one_finding_and_an_ephemeral_one_none(store: RedisStore) -> None:
    """Each non ephemeral hive past the window is one quiet hive finding naming its silence in minutes."""
    _hive(store, "lasting", "no", QUIET_AT)
    _hive(store, "proof", "yes", QUIET_AT)
    _hive(store, "fresh", "no", NOW_MS - registry.QUIET_MS)
    found = quiet_hives.findings(store.redis, NOW_MS)
    assert [(f.id, f.measure, f.threshold) for f in found] == [("quiet-hive/lasting", 60, quiet_hives.THRESHOLD)]
    assert found[0].summary == "Hive lasting has sent no heartbeat for 60 minutes"
    assert found[0].evidence == (f"last heartbeat at {QUIET_AT}",)


@pytest.mark.feature("hive-quiet-sweep")
def test_purge_deletes_every_record_of_a_hive_and_keeps_its_wait_histories(store: RedisStore) -> None:
    """Purge counts the hash, the keys under it and the state record, unindexes the hive and moves wait histories."""
    _hive(store, "proof", "yes", QUIET_AT)
    source = f"{registry.key('proof')}:swarm:sw:wait-history:engineer@1"
    store.redis.hset(source, mapping={"1": "proof"})
    store.redis.set(f"{registry.key('other')}:sessions", "{}")
    assert purge.keys(store.redis, "proof") == [
        registry.key("proof"),
        *store.redis.scan_iter(f"{registry.key('proof')}:*"),
    ]
    assert purge.recorded(store.redis, "proof") is True
    held = sum(store.redis.exists(key) for key in purge.keys(store.redis, "proof"))
    assert held >= 2
    assert purge.forget(store.redis, "proof") == [f"deleted {held + 1} registry records of proof"]
    assert store.redis.hgetall(f"{ROOT}:swarm:sw:wait-history:engineer@1") == {"1": "proof"}
    assert purge.recorded(store.redis, "proof") is False
    assert "proof" not in hive_state.index(store.redis)
    assert store.redis.exists(f"{registry.key('other')}:sessions") == 1


@pytest.mark.feature("hive-quiet-sweep")
def test_purge_counts_only_agents_still_running_on_the_hive(store: RedisStore) -> None:
    """Hosted lists the hive's working agents and leaves finished, ended and elsewhere agents out."""
    names: list[str] = []
    placed = (("proof", "working"), ("proof", "finished"), ("proof", "ended"), ("x", "working"))
    for n, (hive, state) in enumerate(placed):
        name = store.next_name("sw", "eng")
        names.append(name)
        agent = AgentRecord(name, "eng", f"t{n}", seat=f"eng-{n + 1}@sw", hive=hive, state="working")
        started = store.start_execution("sw", agent)
        if state != "working":
            store.put_agent("sw", replace(started, state=state))
    assert [(slug, agent.name) for slug, agent in purge.hosted(store, "proof")] == [("sw", names[0])]


@pytest.mark.feature("hive-quiet-sweep")
@pytest.mark.parametrize(
    ("beat", "expected"),
    [(None, False), (0, False), (1, True), (NOW_MS - registry.QUIET_MS, False), (QUIET_AT, True)],
)
def test_a_hive_is_quiet_only_once_a_beat_is_older_than_the_window(beat: int | None, expected: bool) -> None:
    """A hive without a heartbeat is never quiet; every positive beat ages past the window."""
    record = {} if beat is None else {"heartbeat_at": beat}
    assert registry.quiet(record, NOW_MS) is expected


@pytest.mark.feature("hive-sweep-keeps-a-returning-hive")
@pytest.mark.parametrize("rejoin", ["beat", "undrain"])
def test_a_hive_that_rejoins_during_the_hosted_scan_is_not_purged(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, rejoin: str
) -> None:
    """A hive that beats or is undrained while the sweep scans its agents keeps its record, its index entry and no
    drain of the sweep's own."""
    _hive(store, "proof", "yes", QUIET_AT)
    scan = purge.hosted

    def rejoined(swarms: RedisStore, hive: str) -> list[tuple[str, AgentRecord]]:
        if rejoin == "beat":
            registry.beat(store.redis, hive, {"heartbeat_at": NOW_MS})
        else:
            registry.update(store.redis, hive, ["draining=no"], drain=registry.Drain("worker", "the worker started"))
        return scan(swarms, hive)

    monkeypatch.setattr(purge, "hosted", rejoined)
    lines = sweep.sweep(store, NOW_MS)
    assert lines[0] == "drained quiet ephemeral hive proof"
    assert lines[1] == (
        "kept and undrained hive proof: it beat again while the sweep scanned its agents"
        if rejoin == "beat"
        else "kept hive proof: its record changed while the sweep scanned its agents"
    )
    held = registry.show(store.redis, "proof")
    assert held is not None and (held["ephemeral"], held["draining"]) == ("yes", "no")
    expected = (sweep.OWNER, sweep.RETURNED) if rejoin == "beat" else ("worker", "the worker started")
    assert (held["drains"][-1]["owner"], held["drains"][-1]["reason"]) == expected
    assert "proof" in hive_state.index(store.redis)
    assert store.redis.exists(f"{registry.key('proof')}:sessions") == 1


@pytest.mark.feature("hive-sweep-keeps-a-returning-hive")
def test_a_claimed_purge_keeps_the_index_of_a_hive_whose_record_came_back(store: RedisStore) -> None:
    """A hive that rejoins between the claim and the purge stays indexed; one whose record is still gone is unindexed."""
    _hive(store, "proof", "yes", QUIET_AT)
    assert purge.claim(store.redis, "proof", lambda record: False) is False
    assert purge.recorded(store.redis, "proof") is True
    assert purge.claim(store.redis, "proof", lambda record: True) is True
    assert purge.recorded(store.redis, "proof") is False
    registry.beat(store.redis, "proof", {"heartbeat_at": NOW_MS})
    purge.forget(store.redis, "proof", claimed=True)
    assert purge.recorded(store.redis, "proof") is True
    assert "proof" in hive_state.index(store.redis)
    assert purge.claim(store.redis, "proof", lambda record: True) is True
    purge.forget(store.redis, "proof", claimed=True)
    assert "proof" not in hive_state.index(store.redis)
