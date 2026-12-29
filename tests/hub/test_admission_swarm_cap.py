from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.hub import admission
from scripts.swarm.store import PREFIX, AgentRecord, SwarmConfig, SwarmError
from tests.hub.test_admission import SLUG, ask
from tests.hub.test_admission import rig as rig

KEY = f"{PREFIX}:{SLUG}:admitting"


def execution(rig: SimpleNamespace, lane: str, state: str, hive: str, slug: str = SLUG) -> None:
    name = rig.store.next_name(slug, lane)
    record = AgentRecord(name, lane, "", seat=f"{name}@{slug}", started_at=1, hive=hive)
    agent = rig.store.start_execution(slug, record)
    rig.store.put_agent(slug, replace(agent, state=state))


def second_hub(rig: SimpleNamespace) -> admission.Admission:
    other = admission.Admission(rig.store, rig.ledger, rig.admitter.source, clock=lambda: 7_000)
    other.view = rig.admitter.view
    return other


@pytest.mark.feature("hub-admission-swarm-max-agents")
@pytest.mark.parametrize("state", ["working", "starting", "idle", "handoff"])
def test_an_offer_at_the_swarm_cap_is_held_before_the_claim_with_agents_of_every_hive_counted(
    rig: SimpleNamespace, capsys: pytest.CaptureFixture[str], state: str
) -> None:
    rig.store.update(SLUG, max_agents=2)
    execution(rig, "eng", "working", "hive-b")
    execution(rig, "ci", state, "hive-c")

    assert rig.admitter.admit(SLUG, ask()) == {"held": "2 of 2 agents in the swarm"}
    assert "task=t1 hive=hive-a refused: 2 of 2 agents in the swarm" in capsys.readouterr().err
    assert rig.store.claimant(SLUG, "t1") is None
    assert rig.rows["t1"]["state"] == "open"
    assert len(rig.store.agents(SLUG)) == 2
    assert rig.store.redis.get(KEY) is None


@pytest.mark.feature("hub-admission-swarm-max-agents")
def test_an_offer_below_the_swarm_cap_is_admitted_with_only_live_workers_of_that_swarm_counted(
    rig: SimpleNamespace,
) -> None:
    rig.store.update(SLUG, max_agents=2)
    execution(rig, "review", "starting", "hive-b")
    execution(rig, "master", "working", "hive-a")
    execution(rig, "slave", "working", "hive-a")
    execution(rig, "eng", "ended", "hive-b")
    execution(rig, "plan", "finished", "hive-c")
    rig.store.create(SwarmConfig("other", "/repo", 2, 2))
    execution(rig, "eng", "working", "hive-a", "other")

    first = rig.admitter.admit(SLUG, ask())

    assert first["hive"] == "hive-a"
    assert rig.store.claimant(SLUG, "t1") == first["name"]
    assert rig.admitter.admit(SLUG, ask()) == first
    assert rig.store.redis.get(KEY) is None


@pytest.mark.feature("hub-admission-swarm-max-agents")
def test_a_swarm_cap_of_zero_skips_the_count_and_still_takes_the_lock_its_lanes_are_counted_under(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(admission, "SWARM_WAIT_S", 0)
    rig.store.update(SLUG, max_agents=0)
    execution(rig, "eng", "working", "hive-b")
    rig.store.redis.set(KEY, "another admission")
    assert rig.admitter.admit(SLUG, ask()) == {"held": admission.SWARM_BUSY}
    rig.store.redis.delete(KEY)

    assert rig.admitter.admit(SLUG, ask())["hive"] == "hive-a"
    assert rig.store.redis.get(KEY) is None


@pytest.mark.feature("hub-admission-swarm-max-agents")
def test_two_hubs_admitting_for_two_hives_never_both_claim_the_last_swarm_slot(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.store.update(SLUG, max_agents=1)
    monkeypatch.setattr(admission, "SWARM_WAIT_S", 0)
    other, claim = second_hub(rig), rig.admitter._claim
    raced: list[dict[str, Any] | None] = []

    def racing(*args: Any) -> dict[str, Any] | None:
        assert 0 < rig.store.redis.pttl(KEY) <= admission.SWARM_TURN_S * 1000
        raced.append(other.admit(SLUG, ask(hive="hive-b", task="t2", lane="ci")))
        return claim(*args)

    monkeypatch.setattr(rig.admitter, "_claim", racing)

    assert rig.admitter.admit(SLUG, ask())["hive"] == "hive-a"
    assert raced == [{"held": admission.SWARM_BUSY}]
    assert rig.store.claimant(SLUG, "t2") is None
    assert other.admit(SLUG, ask(hive="hive-b", task="t2", lane="ci")) == {"held": "1 of 1 agents in the swarm"}


@pytest.mark.feature("hub-admission-swarm-max-agents")
def test_an_offer_is_held_once_the_wait_for_a_busy_swarm_turn_ends(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.store.update(SLUG, max_agents=2)
    monkeypatch.setattr(admission, "SWARM_WAIT_S", 0)
    rig.store.redis.set(KEY, "another admission", px=3000)

    assert rig.admitter.admit(SLUG, ask()) == {"held": admission.SWARM_BUSY}
    assert rig.store.claimant(SLUG, "t1") is None


@pytest.mark.feature("hub-admission-swarm-max-agents")
@pytest.mark.parametrize("cap", [1, 2])
def test_the_swarm_lock_is_let_go_once_the_claimed_agent_is_recorded_and_counted(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, cap: int
) -> None:
    rig.store.update(SLUG, max_agents=cap)
    monkeypatch.setattr(admission, "SWARM_WAIT_S", 0)
    other, mark = second_hub(rig), rig.admitter._mark
    raced: list[Any] = []

    def racing(*args: Any) -> dict[str, Any] | None:
        raced.append(other.admit(SLUG, ask(hive="hive-b", task="t2", lane="ci")))
        return mark(*args)

    monkeypatch.setattr(rig.admitter, "_mark", racing)

    assert rig.admitter.admit(SLUG, ask())["hive"] == "hive-a"
    [second] = raced
    if cap == 1:
        assert second == {"held": "1 of 1 agents in the swarm"}
    else:
        assert second["hive"] == "hive-b"


@pytest.mark.feature("hub-admission-swarm-max-agents")
def test_a_failed_start_lets_the_swarm_lock_go_and_a_lapsed_lock_undoes_the_claim(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.store.update(SLUG, max_agents=1)
    start = rig.store.start_execution

    def broken(*args: Any) -> AgentRecord:
        raise RuntimeError("no execution")

    monkeypatch.setattr(rig.store, "start_execution", broken)
    with pytest.raises(RuntimeError, match="no execution"):
        rig.admitter.admit(SLUG, ask())
    assert rig.store.redis.get(KEY) is None

    def lapsed(*args: Any) -> AgentRecord:
        rig.store.redis.set(KEY, "new owner")
        return start(*args)

    monkeypatch.setattr(rig.store, "start_execution", lapsed)
    with pytest.raises(SwarmError, match="lapsed before the agent was recorded"):
        rig.admitter.admit(SLUG, ask())
    assert rig.store.redis.get(KEY) == "new owner"
    assert rig.store.claimant(SLUG, "t1") is None
    assert rig.store.agents(SLUG) == []
    assert rig.rows["t1"]["state"] == "open"
