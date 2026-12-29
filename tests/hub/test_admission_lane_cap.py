"""The hub claim holds an offer once its lane runs its cap of agents, and keeps a left place for its task."""

import json
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.hive import lane_places
from scripts.hub import admission
from scripts.swarm import preempt
from scripts.swarm.store import AgentRecord
from tests.hub.test_admission import SLUG, ask
from tests.hub.test_admission import rig as rig
from tests.hub.test_admission_swarm_cap import second_hub
from tests.swarm.test_readiness import task

NOW = 7_000
CI = {"task": "t2", "lane": "ci"}


def agent(rig: SimpleNamespace, lane: str, task_id: str, state: str = "working", hive: str = "hive-b") -> str:
    name = rig.store.next_name(SLUG, lane)
    record = AgentRecord(name, lane, task_id, seat=f"{name}@{SLUG}", started_at=1, hive=hive)
    started = rig.store.start_execution(SLUG, record)
    rig.store.put_agent(SLUG, replace(started, state=state))
    return name


def offered(rig: SimpleNamespace, task_id: str, lane: str = "ci") -> None:
    row = task(task_id, lane=lane)
    rig.found["tasks"].append(row)
    rig.rows[task_id] = row


def handed_off(rig: SimpleNamespace, name: str, task_id: str, reason: str = "recycle", at: int = NOW - 1_000) -> None:
    left = {"agent": name, "reason": reason, "time": datetime.fromtimestamp(at / 1000, UTC).isoformat()}
    rig.store.put_handoff(SLUG, task_id, "where I stopped", envelope=left)
    rig.store.drop_agent(SLUG, name, at)


def asked_for(rig: SimpleNamespace, waiting: str, victim: str, victim_task: str) -> None:
    redis, key = rig.store.redis, rig.store.key
    redis.sadd(key(SLUG, preempt.WAITING), waiting)
    redis.set(key(SLUG, preempt.EPISODE, waiting), NOW - 1_000)
    redis.set(key(SLUG, preempt.LANE, waiting), "ci")
    redis.set(key(SLUG, preempt.RECENT, victim_task), NOW - 1_000)
    redis.hset(key(SLUG, preempt.VICTIMS), victim, waiting)


def words(answer: Any) -> str:
    return answer["held"]


@pytest.mark.feature("hub-admission-lane-cap")
@pytest.mark.parametrize("state", ["working", "starting", "idle"])
def test_an_offer_of_a_lane_at_its_cap_is_held_before_the_claim_and_spends_no_delivery(
    rig: SimpleNamespace, capsys: pytest.CaptureFixture[str], state: str
) -> None:
    agent(rig, "ci", "a")
    agent(rig, "ci", "b", state, "hive-c")

    answer = rig.admitter.admit(SLUG, ask(**CI))

    assert words(answer) == "2 of 2 ci agents"
    assert answer["wait_ms"] > 0
    assert "task=t2 hive=hive-a refused: 2 of 2 ci agents" in capsys.readouterr().err
    assert rig.store.claimant(SLUG, "t2") is None
    assert rig.rows["t2"]["state"] == "open"
    assert len(rig.store.agents(SLUG)) == 2


@pytest.mark.feature("hub-admission-lane-cap")
def test_with_the_lane_hold_off_the_offer_is_admitted_and_one_line_names_the_lane_and_the_offer(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(lane_places, "HOLDS", False)
    offered(rig, "t3")
    agent(rig, "ci", "a")

    assert rig.admitter.admit(SLUG, ask(**CI))["hive"] == "hive-a"
    assert "lane cap" not in capsys.readouterr().err

    assert rig.admitter.admit(SLUG, ask(task="t3", lane="ci"))["hive"] == "hive-a"
    assert [line for line in capsys.readouterr().err.splitlines() if "lane cap" in line] == [
        "hub: lane cap log only swarm=sw lane=ci task=t3 hive=hive-a would be held: 2 of 2 ci agents"
    ]


@pytest.mark.feature("hub-admission-lane-cap")
def test_an_offer_one_below_the_lane_cap_is_admitted_and_ended_agents_hold_no_place(rig: SimpleNamespace) -> None:
    agent(rig, "ci", "a")
    agent(rig, "ci", "b", "finished")

    assert rig.admitter.admit(SLUG, ask(**CI))["hive"] == "hive-a"


@pytest.mark.feature("hub-admission-lane-cap")
def test_a_full_ci_lane_holds_no_engineer_offer(rig: SimpleNamespace) -> None:
    for each in ("a", "b", "c"):
        agent(rig, "ci", each)

    assert rig.admitter.admit(SLUG, ask())["hive"] == "hive-a"
    assert words(rig.admitter.admit(SLUG, ask(**CI))) == "3 of 2 ci agents"


@pytest.mark.feature("hub-admission-lane-cap")
@pytest.mark.parametrize("scaling, held", [("auto", "1 of 1 ci agents"), ("manual", "")])
def test_the_cap_is_the_autoscaled_ceiling_only_under_automatic_scaling(
    rig: SimpleNamespace, scaling: str, held: str
) -> None:
    rig.store.update(SLUG, scaling=scaling)
    effective = {"eng": 1, "ci": 1, "plan": 0, "review": 0}
    decision = {"autoscale": {}, "effective": effective}
    rig.store.redis.set(rig.store.key(SLUG, "quota-capacity"), json.dumps(decision))
    agent(rig, "ci", "a")

    assert rig.admitter.admit(SLUG, ask(**CI)).get("held", "") == held


@pytest.mark.feature("hub-admission-lane-cap")
def test_a_stored_plan_cap_of_zero_still_starts_the_one_planner_of_the_plan_floor(rig: SimpleNamespace) -> None:
    rig.store.update(SLUG, max_plan=0, scaling="manual")
    offered(rig, "p1", "plan")
    offered(rig, "p2", "plan")

    assert rig.admitter.admit(SLUG, ask(task="p1", lane="plan"))["hive"] == "hive-a"
    assert words(rig.admitter.admit(SLUG, ask(task="p2", lane="plan"))) == "1 of 1 plan agents"


@pytest.mark.feature("hub-admission-lane-cap")
def test_two_hubs_admitting_for_two_hives_never_both_claim_the_last_place_of_a_lane(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.store.update(SLUG, max_agents=50)
    offered(rig, "t3")
    agent(rig, "ci", "a")
    monkeypatch.setattr(admission, "SWARM_WAIT_S", 0)
    other, claim = second_hub(rig), rig.admitter._claim
    raced: list[Any] = []

    def racing(*args: Any) -> Any:
        raced.append(other.admit(SLUG, ask(hive="hive-b", task="t3", lane="ci")))
        return claim(*args)

    monkeypatch.setattr(rig.admitter, "_claim", racing)

    assert rig.admitter.admit(SLUG, ask(**CI))["hive"] == "hive-a"
    assert raced == [{"held": admission.SWARM_BUSY}]
    assert words(other.admit(SLUG, ask(hive="hive-b", task="t3", lane="ci"))) == "2 of 2 ci agents"


@pytest.mark.feature("hub-admission-lane-cap")
@pytest.mark.parametrize("others", [1, 3])
def test_the_successor_of_a_handoff_gets_the_place_its_predecessor_left(rig: SimpleNamespace, others: int) -> None:
    offered(rig, "t3")
    for number in range(others):
        agent(rig, "ci", f"other-{number}")
    predecessor = agent(rig, "ci", "t2")
    handed_off(rig, predecessor, "t2")

    held = words(rig.admitter.admit(SLUG, ask(task="t3", lane="ci")))
    assert held == f"{others} of 2 ci agents with 1 kept for handed off or urgent work"
    assert rig.admitter.admit(SLUG, ask(**CI))["hive"] == "hive-a"
    assert len(rig.store.agents(SLUG)) == others + 1


@pytest.mark.feature("hub-admission-lane-cap")
def test_a_predecessor_still_listed_holds_no_place_against_its_own_successor(rig: SimpleNamespace) -> None:
    offered(rig, "t3")
    agent(rig, "ci", "a")
    agent(rig, "ci", "t2")

    assert words(rig.admitter.admit(SLUG, ask(task="t3", lane="ci"))) == "2 of 2 ci agents"
    assert rig.admitter.admit(SLUG, ask(**CI))["hive"] == "hive-a"


@pytest.mark.feature("hub-admission-lane-cap")
@pytest.mark.parametrize("reason, at", [("exit", NOW - 1_000), ("recycle", NOW - preempt.ANSWER_MS)])
def test_a_parked_task_and_an_old_handoff_keep_no_place(rig: SimpleNamespace, reason: str, at: int) -> None:
    offered(rig, "t3")
    agent(rig, "ci", "a")
    handed_off(rig, agent(rig, "ci", "t2"), "t2", reason, at)

    assert rig.admitter.admit(SLUG, ask(task="t3", lane="ci"))["hive"] == "hive-a"


@pytest.mark.feature("hub-admission-lane-cap")
def test_the_place_an_urgent_task_asked_for_goes_to_it_and_not_to_the_agent_that_gave_it(rig: SimpleNamespace) -> None:
    offered(rig, "t3")
    agent(rig, "ci", "a")
    victim = agent(rig, "ci", "t2")
    asked_for(rig, "t3", victim, "t2")
    urgent = ask(task="t3", lane="ci")

    assert words(rig.admitter.admit(SLUG, urgent)) == "2 of 2 ci agents"

    handed_off(rig, victim, "t2", "operator")

    assert words(rig.admitter.admit(SLUG, ask(**CI))) == "1 of 2 ci agents with 1 kept for handed off or urgent work"
    assert rig.admitter.admit(SLUG, urgent)["hive"] == "hive-a"


@pytest.mark.feature("hub-admission-lane-cap")
def test_a_claim_counts_once_and_its_offer_asked_again_on_a_full_lane_gets_the_same_agent(rig: SimpleNamespace) -> None:
    offered(rig, "t3")
    agent(rig, "ci", "a")
    first = rig.admitter.admit(SLUG, ask(**CI))

    assert words(rig.admitter.admit(SLUG, ask(task="t3", lane="ci"))) == "2 of 2 ci agents"
    assert rig.rows["t3"]["state"] == "open"
    assert rig.admitter.admit(SLUG, ask(**CI))["name"] == first["name"]
    assert len(rig.store.agents(SLUG)) == 2


@pytest.mark.feature("hub-admission-lane-cap")
def test_the_agent_of_a_group_holds_one_place_for_all_its_tasks_and_keeps_it(rig: SimpleNamespace) -> None:
    for each in ("t3", "t4", "t5", "t6"):
        offered(rig, each)
        rig.rows[each]["description"] = f"what {each} asks"
    rig.rows["t2"]["group_members"] = ["t3", "t4"]
    lead = rig.admitter.admit(SLUG, ask(**CI))["name"]

    assert rig.admitter.admit(SLUG, ask(task="t5", lane="ci"))["hive"] == "hive-a"
    assert words(rig.admitter.admit(SLUG, ask(task="t6", lane="ci"))) == "2 of 2 ci agents"
    assert rig.store.claimant(SLUG, "t2") == lead


@pytest.mark.feature("hub-admission-lane-cap")
def test_a_lane_cap_of_zero_starts_no_agent_and_keeps_no_place(rig: SimpleNamespace) -> None:
    rig.store.update(SLUG, max_ci=0, scaling="manual")
    handed_off(rig, agent(rig, "ci", "t2"), "t2")

    assert words(rig.admitter.admit(SLUG, ask(**CI))) == "0 of 0 ci agents"
