"""Two pods of one hive poll one lane: a launch belongs to the pod that started it, with the switch on and off."""

import json
from collections.abc import Callable
from dataclasses import replace
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.hive import admission, pod_identity, presence, registry
from scripts.hive.spoke import Spoke, claim_key
from tests.hive.test_spoke import claim, reading
from tests.hive.test_spoke import live_readiness as live_readiness
from tests.hive.test_spoke import rig as rig

pytestmark = pytest.mark.unit


@pytest.fixture
def acting(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The pod this process acts as, with the switch on."""
    pod = ["pod-0"]
    monkeypatch.setenv(pod_identity.SETTING, "true")
    monkeypatch.setattr(registry, "member_name", lambda: pod[0])
    return pod


def spoke_of(rig: SimpleNamespace, tasks: Any, runtime: Any, alone: Callable[[], bool] = lambda: False) -> Spoke:
    config = replace(rig.config, alone=alone)
    return Spoke(config, rig.bus, runtime, tasks, reading, clock=lambda: rig.clock.now)


def as_pod(acting: list[str], pod: str, act: Callable[[], Any]) -> Any:
    before, acting[0] = acting[0], pod
    try:
        return act()
    finally:
        acting[0] = before


@pytest.mark.feature("hive-pod-owner-acts")
def test_a_pod_that_polls_while_its_sibling_launches_leaves_the_launch_alone(
    rig: SimpleNamespace, acting: list[str]
) -> None:
    ours = spoke_of(rig, rig.tasks, rig.runtime)
    tasks, runtime = Mock(), Mock()
    sibling = as_pod(acting, "pod-1", lambda: spoke_of(rig, tasks, runtime))
    launched = rig.runtime.spawn.return_value
    seen: list[str] = []

    def spawn(_request: Any) -> Any:
        seen.append(as_pod(acting, "pod-1", sibling.poll))
        return launched

    rig.runtime.spawn.side_effect = spawn

    assert ours.poll() == "started"
    assert seen == ["empty"]
    tasks.reopen.assert_not_called()
    runtime.reap.assert_not_called()
    runtime.spawn.assert_not_called()
    assert claim(rig)["state"] == "started"


@pytest.mark.feature("hive-pod-owner-acts")
def test_a_launching_claim_names_its_pod_and_a_sibling_given_the_offer_again_waits(
    rig: SimpleNamespace, acting: list[str]
) -> None:
    ours = spoke_of(rig, rig.tasks, rig.runtime)
    tasks = Mock()
    sibling = as_pod(acting, "pod-1", lambda: spoke_of(rig, tasks, Mock()))
    launched = rig.runtime.spawn.return_value
    seen: list[tuple[dict[str, Any], str]] = []

    def spawn(_request: Any) -> Any:
        rig.queue.offer(replace(rig.event, id="again"))
        seen.append((claim(rig), as_pod(acting, "pod-1", sibling.poll)))
        return launched

    rig.runtime.spawn.side_effect = spawn

    assert ours.poll() == "started"
    [(held, answer)] = seen
    assert (held["owner"], held["member"], held["state"]) == ("hive-a", "pod-0", "launching")
    assert answer == "uncertain"
    tasks.request.assert_not_called()


@pytest.mark.feature("hive-pod-owner-acts")
def test_a_sibling_takes_the_offer_of_a_pod_that_died_while_asking(rig: SimpleNamespace, acting: list[str]) -> None:
    rig.tasks.request.side_effect = admission.Unanswered("no answer")
    assert spoke_of(rig, rig.tasks, rig.runtime).poll() == "asked"
    tasks, runtime = Mock(), Mock()
    tasks.request.return_value = rig.request
    runtime.spawn.return_value = rig.runtime.spawn.return_value
    acting[0] = "pod-1"
    sibling = spoke_of(rig, tasks, runtime)

    rig.clock.now = rig.config.policy.ack_wait_ms
    assert rig.clock.now < presence.TTL_MS
    assert sibling.poll() == "busy"
    tasks.request.assert_not_called()

    rig.clock.now = presence.TTL_MS + rig.config.policy.ack_wait_ms
    assert sibling.poll() == "started"
    runtime.spawn.assert_called_once()


@pytest.mark.feature("hive-pod-owner-acts")
def test_a_sibling_never_takes_over_the_launch_of_a_pod_that_went_quiet(
    rig: SimpleNamespace, acting: list[str]
) -> None:
    left = {"state": "launching", "owner": "hive-a", "member": "pod-0", "name": "agent-a"}
    rig.bus.state("spoke-work").create(claim_key(rig.event), json.dumps(left).encode())
    presence.beat(rig.bus, "hive-a", rig.clock.now)
    tasks, runtime = Mock(), Mock()
    acting[0] = "pod-1"
    sibling = spoke_of(rig, tasks, runtime)

    rig.clock.now += presence.TTL_MS
    assert sibling.poll() == "uncertain"
    assert presence.pod_lost(rig.bus, "hive-a", "pod-0", rig.clock.now)
    tasks.request.assert_not_called()
    runtime.spawn.assert_not_called()
    assert claim(rig) == left


def kept_under_the_old_key(rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    """A launch this hive left pending on a release that did not name its pods."""
    monkeypatch.setenv(pod_identity.SETTING, "false")
    old = spoke_of(rig, rig.tasks, rig.runtime)
    state = json.dumps({"state": "launching", "owner": "hive-a", "name": "agent-a"}).encode()
    rig.bus.state("spoke-work").create(claim_key(rig.event), state)
    pending = json.dumps({"event": rig.event.to_dict(), "attempt": 1}).encode()
    rig.bus.state("spoke-pending").create(old._pending_key, pending)
    monkeypatch.setenv(pod_identity.SETTING, "true")


@pytest.mark.feature("hive-pod-owner-acts")
def test_a_launch_pending_under_the_old_key_is_recovered_once_by_a_pod_alone_in_its_hive(
    rig: SimpleNamespace, acting: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    kept_under_the_old_key(rig, monkeypatch)
    rig.runtime.find.return_value = SimpleNamespace(ok=True, value=None)
    others = [True]
    ours = spoke_of(rig, rig.tasks, rig.runtime, alone=lambda: not others[0])

    ours._recover(Mock())
    rig.tasks.reopen.assert_not_called()

    others[0] = False
    ours._recover(Mock())
    ours._recover(Mock())
    spoke_of(rig, rig.tasks, rig.runtime, alone=lambda: True)._recover(Mock())
    rig.tasks.reopen.assert_called_once_with(rig.event)
    assert claim(rig) == {"state": "ready"}


@pytest.mark.feature("hive-pod-owner-acts")
def test_the_switch_off_keeps_the_key_and_the_claim_as_they_were(
    rig: SimpleNamespace, acting: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    named = spoke_of(rig, rig.tasks, rig.runtime)
    monkeypatch.setenv(pod_identity.SETTING, "false")
    alone = Mock()
    unnamed = spoke_of(rig, rig.tasks, rig.runtime, alone=alone)
    sibling = as_pod(acting, "pod-1", lambda: spoke_of(rig, rig.tasks, rig.runtime))
    launched = rig.runtime.spawn.return_value
    seen: list[dict[str, Any]] = []

    def spawn(_request: Any) -> Any:
        seen.append(claim(rig))
        return launched

    rig.runtime.spawn.side_effect = spawn

    assert unnamed.poll() == "started"
    assert unnamed._pending_key == sibling._pending_key == rig.spoke._pending_key != named._pending_key
    assert seen == [{"state": "launching", "owner": "hive-a", "name": "agent-a"}]
    alone.assert_not_called()
