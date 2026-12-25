"""The hub admits no offer once the swarm's live workers across every hive reach its max agents: the count and the
claim up to the started execution run under one lock every hub pod shares."""

from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.hub import admission
from scripts.swarm.store import AgentRecord, SwarmConfig
from tests.hub.test_admission import SLUG, ask
from tests.hub.test_admission import rig as rig

KEY = f"swarm:{SLUG}:admitting"


def running(rig: SimpleNamespace, lane: str, seat: str, state: str, hive: str, slug: str = SLUG) -> None:
    record = AgentRecord(rig.store.next_name(slug, lane), lane, "", seat=f"{seat}@{slug}", started_at=1, hive=hive)
    agent = rig.store.start_execution(slug, record)
    rig.store.put_agent(slug, replace(agent, state=state))


def second_hub(rig: SimpleNamespace) -> admission.Admission:
    other = admission.Admission(rig.store, rig.ledger, rig.admitter.source, clock=lambda: 7_000)
    other.view = rig.admitter.view
    return other


@pytest.mark.feature("hub-admission-swarm-max-agents")
@pytest.mark.parametrize("state", ["working", "starting", "idle"])
def test_an_offer_at_the_swarm_cap_is_held_before_any_claim(
    rig: SimpleNamespace, capsys: pytest.CaptureFixture[str], state: str
) -> None:
    rig.store.update(SLUG, max_agents=2)
    running(rig, "eng", "eng-1", "working", "hive-b")
    running(rig, "ci", "ci-1", state, "hive-c")

    assert rig.admitter.admit(SLUG, ask()) == {"held": "2 of 2 agents in the swarm"}

    assert rig.store.claimant(SLUG, "t1") is None
    assert rig.rows["t1"]["state"] == "open"
    assert rig.ledger.writes == []
    assert len(rig.store.agents(SLUG)) == 2
    assert rig.store.redis.get(KEY) is None
    assert capsys.readouterr().err.splitlines() == [
        f"hub: events admission swarm={SLUG} task=t1 hive=hive-a refused: 2 of 2 agents in the swarm"
    ]


@pytest.mark.feature("hub-admission-swarm-max-agents")
def test_below_the_swarm_cap_admits_and_leaves_out_masters_slaves_ended_agents_and_other_swarms(
    rig: SimpleNamespace,
) -> None:
    rig.store.update(SLUG, max_agents=2)
    rig.store.create(SwarmConfig("other", "/repo", 2, 2))
    running(rig, "review", "review-1", "starting", "hive-b")
    running(rig, "master", "master", "working", "hive-a")
    running(rig, "slave", "slave", "working", "hive-a")
    running(rig, "eng", "eng-1", "ended", "hive-b")
    running(rig, "plan", "plan-1", "finished", "hive-c")
    running(rig, "eng", "eng-1", "working", "hive-a", "other")

    admitted = rig.admitter.admit(SLUG, ask())

    assert admitted is not None and admitted["hive"] == "hive-a"
    assert rig.store.claimant(SLUG, "t1") == admitted["name"]
    assert rig.admitter.admit(SLUG, ask()) == admitted
    assert rig.store.redis.get(KEY) is None


@pytest.mark.feature("hub-admission-swarm-max-agents")
def test_a_swarm_cap_of_zero_counts_nothing_and_takes_no_lock(rig: SimpleNamespace) -> None:
    rig.store.update(SLUG, max_agents=0)
    running(rig, "eng", "eng-1", "working", "hive-b")
    rig.store.redis.set(KEY, "another admission")

    admitted = rig.admitter.admit(SLUG, ask())

    assert admitted is not None and admitted["hive"] == "hive-a"
    assert rig.store.redis.get(KEY) == "another admission"


@pytest.mark.feature("hub-admission-swarm-max-agents")
def test_two_hubs_racing_across_two_hives_never_claim_the_last_swarm_slot_twice(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.store.update(SLUG, max_agents=1)
    monkeypatch.setattr(admission, "SWARM_WAIT_S", 0)
    other = second_hub(rig)
    claim = rig.admitter._claim
    raced: list[dict[str, Any] | None] = []

    def racing(*args: Any) -> dict[str, Any] | None:
        raced.append(other.admit(SLUG, ask(hive="hive-b", task="t2", lane="ci")))
        return claim(*args)

    monkeypatch.setattr(rig.admitter, "_claim", racing)

    first = rig.admitter.admit(SLUG, ask())

    assert first is not None and first["hive"] == "hive-a"
    assert raced == [{"held": "another admission for the swarm is in progress"}]
    assert rig.store.claimant(SLUG, "t2") is None
    assert other.admit(SLUG, ask(hive="hive-b", task="t2", lane="ci")) == {"held": "1 of 1 agents in the swarm"}


@pytest.mark.feature("hub-admission-swarm-max-agents")
def test_another_hive_counts_an_admission_still_claiming_once_its_execution_started(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.store.update(SLUG, max_agents=1)
    other = second_hub(rig)
    start, mark = rig.store.start_execution, rig.admitter._mark
    locked: list[bool] = []
    raced: list[dict[str, Any] | None] = []

    def starting(*args: Any) -> AgentRecord:
        locked.append(rig.store.redis.get(KEY) is not None)
        return start(*args)

    def marking(*args: Any) -> dict[str, Any] | None:
        locked.append(rig.store.redis.get(KEY) is not None)
        raced.append(other.admit(SLUG, ask(hive="hive-b", task="t2", lane="ci")))
        return mark(*args)

    monkeypatch.setattr(rig.store, "start_execution", starting)
    monkeypatch.setattr(rig.admitter, "_mark", marking)

    first = rig.admitter.admit(SLUG, ask())

    assert first is not None and first["hive"] == "hive-a"
    assert locked == [True, False]
    assert raced == [{"held": "1 of 1 agents in the swarm"}]
    assert rig.store.claimant(SLUG, "t2") is None


@pytest.mark.feature("hub-admission-swarm-max-agents")
def test_a_failed_claim_frees_the_swarm_lock_and_a_lapsed_one_leaves_the_next_owner_its_lock(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.store.update(SLUG, max_agents=1)
    claim = rig.admitter._claim

    def broken(*args: Any) -> None:
        assert rig.store.redis.get(KEY) is not None
        raise RuntimeError("claim failed")

    monkeypatch.setattr(rig.admitter, "_claim", broken)
    with pytest.raises(RuntimeError, match="claim failed"):
        rig.admitter.admit(SLUG, ask())
    assert rig.store.redis.get(KEY) is None

    def lapsed(*args: Any) -> dict[str, Any] | None:
        rig.store.redis.set(KEY, "next owner")
        return claim(*args)

    monkeypatch.setattr(rig.admitter, "_claim", lapsed)
    admitted = rig.admitter.admit(SLUG, ask())

    assert admitted is not None and admitted["hive"] == "hive-a"
    assert rig.store.redis.get(KEY) == "next owner"
