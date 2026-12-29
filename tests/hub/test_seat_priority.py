from types import SimpleNamespace

import pytest

from scripts import seat_priority
from scripts.swarm.store import AgentRecord
from tests.hub.test_admission import SLUG, ask, rig

__all__ = ["rig"]


@pytest.mark.feature("seat-priority-one-order")
def test_hub_grant_holds_a_worker_behind_a_waiting_master(rig: SimpleNamespace) -> None:
    seat_priority.decide(
        rig.store.redis,
        seat_priority.Request(SLUG, "waiting-master", "master", hive="one"),
        seat_priority.Resource("hive:one", 1, 0),
        now_ms=7_000,
    )
    answer = rig.admitter.admit(SLUG, ask(hive="one"))
    assert answer is not None and "waiting master" in answer.get("held", "")
    assert rig.store.claimant(SLUG, "t1") is None


@pytest.mark.feature("seat-priority-one-order")
def test_hub_counts_master_and_slave_against_the_hive_cap(rig: SimpleNamespace) -> None:
    from scripts.hive import registry

    registry.update(rig.store.redis, "one", ["max-agents=1"])
    rig.store.start_execution(
        SLUG,
        AgentRecord(
            rig.store.next_name(SLUG, "master"),
            "master",
            "master",
            hive="one",
            seat=f"master@{SLUG}",
            state="working",
        ),
    )
    answer = rig.admitter.admit(SLUG, ask(hive="one"))
    assert answer is not None and "held" in answer
    assert rig.store.claimant(SLUG, "t1") is None


@pytest.mark.feature("seat-priority-one-order")
def test_hub_releases_a_finished_record_without_waiting_for_reaping(rig: SimpleNamespace) -> None:
    from dataclasses import replace

    from scripts.hive import registry

    registry.update(rig.store.redis, "one", ["max-agents=1"])
    agent = rig.store.start_execution(
        SLUG,
        AgentRecord(
            rig.store.next_name(SLUG, "expert"),
            "expert",
            "expert",
            hive="one",
            seat=f"expert-1@{SLUG}",
        ),
    )
    rig.store.put_agent(SLUG, replace(agent, state="finished"))
    answer = rig.admitter.admit(SLUG, ask(hive="one"))
    assert answer is not None and "held" not in answer
