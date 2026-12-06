from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.hub import admission
from scripts.swarm.store import AgentRecord, SwarmConfig
from tests.hub.test_admission import SLUG, ask
from tests.hub.test_admission import rig as rig


def configure(rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, cap: int) -> None:
    monkeypatch.setenv("AGENTIHOOKS_STATE_BACKEND", "redis")
    rig.store.update(SLUG, max_agents=cap)


def execution(rig: SimpleNamespace, lane: str, state: str, hive: str, slug: str = SLUG) -> None:
    name = rig.store.next_name(slug, lane)
    record = AgentRecord(name, lane, "", seat=f"{name}@{slug}", started_at=1, hive=hive)
    agent = rig.store.start_execution(slug, record)
    rig.store.put_agent(slug, replace(agent, state=state))


@pytest.mark.feature("hub-admission-swarm-max-agents")
@pytest.mark.parametrize("state", ["working", "starting", "idle", "handoff"])
def test_swarm_cap_refuses_workers_and_pending_admissions_across_hives_before_claim(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    configure(rig, monkeypatch, 2)
    execution(rig, "eng", "working", "hive-b")
    execution(rig, "ci", state, "hive-c")

    assert rig.admitter.admit(SLUG, ask()) == {"held": "2 of 2 agents in the swarm"}
    assert rig.store.claimant(SLUG, "t1") is None
    assert rig.rows["t1"]["state"] == "open"
    assert len(rig.store.execution_registry.agents(SLUG)) == 2
    assert rig.store.redis.get(f"swarm:{SLUG}:admitting") is None


@pytest.mark.feature("hub-admission-swarm-max-agents")
def test_swarm_below_cap_admits_and_ignores_masters_terminal_agents_and_other_swarms(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure(rig, monkeypatch, 2)
    execution(rig, "review", "starting", "hive-b")
    execution(rig, "master", "working", "hive-a")
    execution(rig, "eng", "ended", "hive-b")
    execution(rig, "plan", "finished", "hive-c")
    rig.store.create(SwarmConfig("other", "/repo", 2, 2))
    execution(rig, "eng", "working", "hive-a", "other")

    first = rig.admitter.admit(SLUG, ask())

    assert first is not None and first["hive"] == "hive-a"
    assert rig.store.claimant(SLUG, "t1") == first["name"]
    assert rig.admitter.admit(SLUG, ask()) == first
    assert rig.store.redis.get(f"swarm:{SLUG}:admitting") is None


@pytest.mark.feature("hub-admission-swarm-max-agents")
def test_zero_swarm_cap_skips_capacity_and_lock(rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    configure(rig, monkeypatch, 0)
    execution(rig, "eng", "working", "hive-b")
    rig.store.redis.set(f"swarm:{SLUG}:admitting", "another admission")

    admitted = rig.admitter.admit(SLUG, ask())

    assert admitted is not None and admitted["hive"] == "hive-a"
    assert rig.store.redis.get(f"swarm:{SLUG}:admitting") == "another admission"


@pytest.mark.feature("hub-admission-swarm-max-agents")
def test_two_hubs_racing_across_two_hives_cannot_claim_the_last_swarm_slot_twice(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure(rig, monkeypatch, 1)
    monkeypatch.setattr(admission, "TURN_TRIES", 1)
    monkeypatch.setattr(admission, "TURN_WAIT_S", 0)
    other = admission.Admission(rig.store, rig.ledger, rig.admitter.source, clock=lambda: 7_000)
    other.view = rig.admitter.view
    claim = rig.admitter._claim
    raced: list[dict[str, Any] | None] = []

    def racing(*args: Any) -> dict[str, Any] | None:
        raced.append(other.admit(SLUG, ask(hive="hive-b", task="t2", lane="ci")))
        return claim(*args)

    monkeypatch.setattr(rig.admitter, "_claim", racing)

    first = rig.admitter.admit(SLUG, ask())

    assert first is not None and first["hive"] == "hive-a"
    assert raced == [{"held": admission.BUSY}]
    assert rig.store.claimant(SLUG, "t2") is None
    assert other.admit(SLUG, ask(hive="hive-b", task="t2", lane="ci")) == {"held": "1 of 1 agents in the swarm"}
    assert rig.store.redis.get(f"swarm:{SLUG}:admitting") is None


@pytest.mark.feature("hub-admission-swarm-max-agents")
def test_two_hives_count_the_first_pending_admission_once_its_swarm_lock_expires(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure(rig, monkeypatch, 1)
    other = admission.Admission(rig.store, rig.ledger, rig.admitter.source, clock=lambda: 7_000)
    other.view = rig.admitter.view
    claim = rig.admitter._claim
    raced: list[dict[str, Any] | None] = []

    def racing(*args: Any) -> dict[str, Any] | None:
        result = claim(*args)
        key = f"swarm:{SLUG}:admitting"
        assert 0 < rig.store.redis.pttl(key) <= 600_000
        rig.store.redis.delete(key)
        raced.append(other.admit(SLUG, ask(hive="hive-b", task="t2", lane="ci")))
        return result

    monkeypatch.setattr(rig.admitter, "_claim", racing)

    first = rig.admitter.admit(SLUG, ask())

    assert first is not None and first["hive"] == "hive-a"
    assert raced == [{"held": "1 of 1 agents in the swarm"}]
    assert rig.store.claimant(SLUG, "t2") is None


@pytest.mark.feature("hub-admission-swarm-max-agents")
def test_swarm_lock_releases_after_claim_failure_and_preserves_a_new_owner(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure(rig, monkeypatch, 1)
    claim = rig.admitter._claim

    def broken(*args: Any) -> None:
        raise RuntimeError("claim failed")

    monkeypatch.setattr(rig.admitter, "_claim", broken)
    with pytest.raises(RuntimeError, match="claim failed"):
        rig.admitter.admit(SLUG, ask())
    assert rig.store.redis.get(f"swarm:{SLUG}:admitting") is None

    def replaced(*args: Any) -> dict[str, Any] | None:
        result = claim(*args)
        rig.store.redis.set(f"swarm:{SLUG}:admitting", "new owner")
        return result

    monkeypatch.setattr(rig.admitter, "_claim", replaced)
    admitted = rig.admitter.admit(SLUG, ask())
    assert admitted is not None and admitted["hive"] == "hive-a"
    assert rig.store.redis.get(f"swarm:{SLUG}:admitting") == "new owner"


@pytest.mark.feature("hub-admission-swarm-max-agents")
def test_swarm_cleanup_does_not_delete_a_successor_between_ownership_read_and_release(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure(rig, monkeypatch, 1)
    redis = rig.store.redis
    key = f"swarm:{SLUG}:admitting"
    get, evaluate, claim = redis.get, redis.eval, rig.admitter._claim

    def replaced_get(name: str, *args: Any, **kwargs: Any) -> Any:
        value = get(name, *args, **kwargs)
        if name == key:
            redis.set(key, "successor")
        return value

    def replaced_eval(script: str, keys: int, *args: Any) -> Any:
        if args[0] == key:
            redis.set(key, "successor")
        return evaluate(script, keys, *args)

    def admitted(*args: Any) -> dict[str, Any] | None:
        result = claim(*args)
        monkeypatch.setattr(redis, "get", replaced_get)
        monkeypatch.setattr(redis, "eval", replaced_eval)
        return result

    monkeypatch.setattr(rig.admitter, "_claim", admitted)
    result = rig.admitter.admit(SLUG, ask())

    assert result is not None and result["hive"] == "hive-a"
    assert get(key) == "successor"
