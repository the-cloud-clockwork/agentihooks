"""What a hive writes and sends about its own pod, with the pod identity switch on and off."""

import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts.events.bus import Bus
from scripts.events.config import BusConfig
from scripts.events.memory import open_bus
from scripts.hive import admission, lanes, pod_identity, presence, registry
from scripts.hive.spoke import Spoke
from tests.hive.test_controller_launch import live_order
from tests.hive.test_controller_launch import setup as controller
from tests.hive.test_lanes import hub as hub
from tests.hive.test_lanes import offer
from tests.hive.test_orders import setup as setup
from tests.hive.test_spoke import live_readiness as live_readiness
from tests.hive.test_spoke import reading
from tests.hive.test_spoke import rig as rig

controller = controller


@pytest.fixture(autouse=True)
def _pod(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(pod_identity.SETTING, "true")
    monkeypatch.setattr(registry, "member_name", lambda: "pod-0")


@pytest.fixture
def bus():
    opened = open_bus(BusConfig())
    yield opened
    opened.close()


def _beats(bus: Bus, key: str) -> dict[str, object] | None:
    entry = bus.state(presence.BUCKET).get(key)
    return json.loads(entry.value) if entry else None


@pytest.mark.feature("hive-pod-identity")
def test_a_beat_renews_the_hive_and_its_own_pod(bus: Bus) -> None:
    presence.beat(bus, "hive-a", 1_000)
    presence.beat(bus, "hive-a", 2_000)

    assert _beats(bus, "hive-a") == {"heartbeat_ms": 2_000, "expires_ms": 47_000, "member": "pod-0"}
    assert _beats(bus, "hive-a/pod-0") == {"heartbeat_ms": 2_000, "expires_ms": 47_000}


@pytest.mark.feature("hive-pod-identity")
def test_a_beat_with_the_switch_off_writes_only_the_hive_as_before(bus: Bus, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(pod_identity.SETTING)

    presence.beat(bus, "hive-a", 1_000)

    assert _beats(bus, "hive-a") == {"heartbeat_ms": 1_000, "expires_ms": 46_000}
    assert _beats(bus, "hive-a/pod-0") is None


@pytest.mark.feature("hive-pod-identity")
def test_a_pod_is_lost_only_once_its_beat_lapsed_and_another_pod_beat_the_hive_last(
    bus: Bus, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert not presence.pod_lost(bus, "hive-a", "pod-0", 99_000)
    presence.beat(bus, "hive-a", 1_000)
    assert not presence.pod_lost(bus, "hive-a", "pod-0", 99_000)

    monkeypatch.setattr(registry, "member_name", lambda: "pod-1")
    presence.beat(bus, "hive-a", 2_000)
    assert not presence.pod_lost(bus, "hive-a", "pod-0", 45_999)
    assert presence.pod_lost(bus, "hive-a", "pod-0", 46_000)
    assert not presence.pod_lost(bus, "hive-a", "pod-1", 46_000)
    assert not presence.pod_lost(bus, "hive-a", "pod-2", 46_000)
    assert not presence.pod_lost(bus, "hive-a", "", 46_000)

    monkeypatch.setenv(pod_identity.SETTING, "false")
    presence.beat(bus, "hive-a", 3_000)
    assert not presence.pod_lost(bus, "hive-a", "pod-0", 46_000)


@pytest.mark.feature("hive-pod-identity")
@pytest.mark.parametrize("on", [True, False])
def test_every_ask_of_a_lane_names_the_pod_only_while_the_switch_is_on(
    hub: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, on: bool
) -> None:
    monkeypatch.setenv(pod_identity.SETTING, str(on))
    tasks = lanes.LaneTasks(hub.bus, "hive-a", Mock())

    tasks.reopen(offer())

    [(op, _, request)] = hub.hub.seen
    assert op == "reopen"
    assert request.get("member") == ("pod-0" if on else None)
    assert ("member" in request) is on


@pytest.mark.feature("hive-pod-identity")
def test_an_offer_the_hub_keeps_for_a_sibling_raises_held_with_its_wait(hub: SimpleNamespace) -> None:
    hub.hub.admitted = {"held": "kept", admission.WAIT_MS: 40_000}

    with pytest.raises(admission.Held, match="kept") as raised:
        lanes.LaneTasks(hub.bus, "hive-a", Mock()).request(offer())

    assert raised.value.wait_ms == 40_000


@pytest.mark.feature("hive-pod-identity")
@pytest.mark.parametrize("on", [True, False])
def test_the_started_event_names_the_pod_only_while_the_switch_is_on(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, on: bool
) -> None:
    monkeypatch.setenv(pod_identity.SETTING, str(on))
    published = []
    real_publish = rig.bus.events.publish
    rig.bus.events.publish = lambda subject, event: (published.append(event), real_publish(subject, event))[1]

    assert rig.spoke.poll() == "started"

    [event] = published
    assert event.data["hive"] == "hive-a"
    assert ("member" in event.data) is on
    assert event.data.get("member") == ("pod-0" if on else None)


@pytest.mark.feature("hive-pod-identity")
def test_an_offer_kept_for_a_sibling_goes_back_at_once_and_is_not_asked_for_again_until_its_wait_ends(
    rig: SimpleNamespace,
) -> None:
    clock = lambda: rig.clock.now  # noqa: E731
    rig.tasks.request.side_effect = admission.Held("kept", 60_000)
    asking = Spoke(rig.config, rig.bus, rig.runtime, rig.tasks, reading, clock=clock)
    sibling_tasks = Mock()
    sibling_tasks.request.return_value = rig.request
    sibling = Spoke(replace(rig.config, hive="hive-b"), rig.bus, rig.runtime, sibling_tasks, reading, clock=clock)

    assert asking.poll() == "held"
    for now in range(5_000, 60_000, 5_000):
        rig.clock.now = now
        assert asking.poll() == "empty"
    rig.tasks.request.assert_called_once_with(rig.event)

    rig.clock.now = 60_000
    assert sibling.poll() == "started"
    rig.runtime.spawn.assert_called_once()


@pytest.mark.feature("hive-pod-identity")
def test_an_offer_kept_for_a_sibling_is_asked_for_again_once_its_wait_ended(rig: SimpleNamespace) -> None:
    rig.tasks.request.side_effect = [admission.Held("kept", 60_000), rig.request]
    asking = Spoke(rig.config, rig.bus, rig.runtime, rig.tasks, reading, clock=lambda: rig.clock.now)

    assert asking.poll() == "held"
    rig.clock.now = 60_000
    assert asking.poll() == "started"


@pytest.mark.feature("hive-pod-identity")
@pytest.mark.parametrize("on", [True, False])
def test_the_launch_acknowledgement_names_the_pod_only_while_the_switch_is_on(
    setup: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, on: bool
) -> None:
    monkeypatch.setenv(pod_identity.SETTING, str(on))
    setup.orders.send("host", setup.order)

    assert setup.consumer.poll() == 1

    execution = setup.orders.ack(setup.order).execution
    assert ("member" in execution) is on
    assert execution.get("member") == ("pod-0" if on else None)


@pytest.mark.feature("hive-pod-identity")
@pytest.mark.parametrize("on", [True, False])
def test_the_controller_records_the_acknowledged_pod_only_while_its_switch_is_on(
    controller: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, on: bool
) -> None:
    _, order, ack = live_order(controller)
    assert ack.execution["member"] == "pod-0"
    monkeypatch.setenv(pod_identity.SETTING, str(on))

    assert controller.launcher.complete(order, ack).ok

    live = controller.store.execution_registry.get("fixture", order.execution_id)
    assert (live.state, live.member) == ("working", "pod-0" if on else "")
