"""Two pods of one hive read one stop consumer: only the pod that runs the agent ends it and reports its exit."""

import json
from dataclasses import replace
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.hive import execution_events, execution_stop, lanes, pod_identity, registry
from tests.hive.test_execution_stop import HIVE, SLUG, end_claim, exits, outcome, runtime
from tests.hive.test_execution_stop import rig as rig

pytestmark = pytest.mark.unit
NOW = 1_793_166_000_000


@pytest.fixture
def pods(rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Both pods of hive-a live, the clock their heartbeats are judged by and the pod this process acts as."""
    found = SimpleNamespace(acting="pod-1", now=NOW)
    monkeypatch.setenv("AGENTIHOOKS_STATE_BACKEND", "redis")
    monkeypatch.setenv(pod_identity.SETTING, "true")
    monkeypatch.setattr(registry, "member_name", lambda: found.acting)
    monkeypatch.setattr(registry, "wall_ms", lambda: found.now)
    registry.beat(rig.store.redis, HIVE, {"heartbeat_at": NOW})
    for pod in ("pod-0", "pod-1"):
        registry.join(rig.store.redis, HIVE, pod, NOW)
    return found


def without_the_agent() -> Mock:
    """The runtime of a pod that does not run the agent."""
    found = runtime()
    found.find.return_value = outcome(value=None)
    return found


def stopper(rig: SimpleNamespace, hive: Any) -> execution_stop.Stopper:
    found = execution_stop.Stopper(rig.bus, SLUG, HIVE, hive)
    found.redis = rig.store.redis
    return found


def send(rig: SimpleNamespace, member: str) -> None:
    agent = replace(rig.agent, member=member)
    assert execution_stop.stop(rig.bus, SLUG, agent, "launch check failed") == execution_stop.SENT


@pytest.mark.feature("hive-pod-owner-acts")
def test_a_stop_read_by_the_sibling_leaves_the_agent_running_and_goes_to_its_own_pod(
    rig: SimpleNamespace, pods: SimpleNamespace
) -> None:
    send(rig, "pod-0")
    sibling, owner = without_the_agent(), runtime()

    assert stopper(rig, sibling).poll() == [execution_stop.SIBLING]
    sibling.reap.assert_not_called()
    assert exits(rig.bus) == []

    pods.acting = "pod-0"
    assert stopper(rig, owner).poll() == []
    rig.now[0] = execution_stop.HAND_BACK_MS
    assert stopper(rig, owner).poll() == [execution_stop.STOPPED]
    owner.reap.assert_called_once_with(rig.agent.name)
    assert len(exits(rig.bus)) == 1


@pytest.mark.feature("hive-pod-owner-acts")
def test_any_pod_settles_a_stop_once_the_owning_pod_is_gone(rig: SimpleNamespace, pods: SimpleNamespace) -> None:
    send(rig, "pod-0")
    pods.now = NOW + registry.LIVE_MS + 1
    registry.join(rig.store.redis, HIVE, "pod-1", pods.now)

    assert stopper(rig, without_the_agent()).poll() == [execution_stop.STOPPED]
    assert len(exits(rig.bus)) == 1


@pytest.mark.feature("hive-pod-owner-acts")
def test_a_stop_follows_the_pod_on_the_agent_record_over_the_one_that_started_it(
    rig: SimpleNamespace, pods: SimpleNamespace
) -> None:
    key = execution_events.identity(SLUG, rig.agent.name, rig.agent.generation)
    starts = rig.bus.for_swarm(SLUG).state(execution_events.STARTS)
    first = replace(rig.started, data={**rig.started.data, "member": "pod-0"})
    starts.update(key, json.dumps(first.to_dict()).encode(), starts.get(key).revision)
    send(rig, "pod-1")

    pods.acting = "pod-0"
    assert stopper(rig, without_the_agent()).poll() == [execution_stop.SIBLING]
    assert exits(rig.bus) == []


@pytest.mark.feature("hive-pod-owner-acts")
@pytest.mark.parametrize(("ended", "expected"), [(False, "sibling"), (True, "ended")])
def test_a_stop_for_an_agent_no_record_places_is_left_to_the_pod_that_finds_it(
    rig: SimpleNamespace, pods: SimpleNamespace, ended: bool, expected: str
) -> None:
    send(rig, "")
    if ended:
        end_claim(rig, "exited")

    assert stopper(rig, without_the_agent()).poll() == [expected]
    assert exits(rig.bus) == []


@pytest.mark.feature("hive-pod-owner-acts")
def test_the_switch_off_sends_no_pod_and_settles_as_before(
    rig: SimpleNamespace, pods: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(pod_identity.SETTING, "false")
    asked = execution_stop.request(rig.started, "why", "pod-0")
    assert asked.data == {"name": rig.agent.name, "hive": HIVE, "reason": "why"}
    send(rig, "pod-0")

    assert stopper(rig, without_the_agent()).poll() == [execution_stop.STOPPED]
    assert len(exits(rig.bus)) == 1


@pytest.mark.feature("hive-pod-owner-acts")
def test_the_lane_loop_hands_its_stoppers_the_store_the_pods_are_read_from(
    rig: SimpleNamespace, pods: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(lanes.readiness, "Source", lambda store: SimpleNamespace(slugs=lambda: [SLUG]))
    send(rig, "pod-0")

    assert lanes.stop_once(rig.store, rig.bus, without_the_agent(), HIVE, {}) == [execution_stop.SIBLING]
    assert exits(rig.bus) == []
