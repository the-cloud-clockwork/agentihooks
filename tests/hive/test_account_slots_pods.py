"""Two pods of one hive hold the seats of one account: a row each, summed under the ceiling."""

import json
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.events.config import BusConfig
from scripts.events.memory import open_bus
from scripts.hive import account_slots, pod_identity, registry
from scripts.hub import slots
from tests.hive.test_account_slots import reading

pytestmark = pytest.mark.unit
WORKING = {"pane": {"state": "working"}}


@pytest.fixture
def hub(monkeypatch: pytest.MonkeyPatch) -> Iterator[SimpleNamespace]:
    """A hub that answers the seat requests of hive one, sent by the pod ``acting`` names."""
    bus: Any = open_bus(BusConfig(scoped=True), clock=lambda: found.now)
    found = SimpleNamespace(bus=bus, acting="pod-0", now=1000, report=reading(cap=3))
    monkeypatch.setenv(pod_identity.SETTING, "true")
    monkeypatch.setattr(registry, "member_name", lambda: found.acting)
    slots.serve(bus, clock=lambda: found.now)
    ask = account_slots.asker(bus.for_swarm("rig"), "rig", "one")
    found.remote = account_slots.Remote(ask, "one", lambda: found.report)
    yield found
    bus.close()


def stored(hub: SimpleNamespace) -> dict[str, Any]:
    return json.loads(hub.bus.state(slots.BUCKETS[0]).get(account_slots.key("claude", "a")).value)


def beat(hub: SimpleNamespace, pod: str, report: dict[str, Any], *running: str) -> None:
    hub.acting = pod
    hub.remote.heartbeat(report, dict.fromkeys(running, WORKING))


@pytest.mark.feature("hive-pod-parts")
def test_the_sessions_of_two_pods_add_up_and_the_ceiling_holds(hub: SimpleNamespace) -> None:
    beat(hub, "pod-0", reading(cap=3, sessions=1))
    beat(hub, "pod-1", reading(cap=3, sessions=1))
    assert set(stored(hub)["hives"]) == {"one/pod-0", "one/pod-1"}

    hub.report = reading(cap=3, sessions=1)
    assert hub.remote.take("first", "claude") == "a"
    assert hub.remote.take("second", "claude") is None


@pytest.mark.feature("hive-pod-parts")
def test_a_pod_without_the_account_never_closes_the_seats_its_sibling_holds(hub: SimpleNamespace) -> None:
    assert hub.remote.take("first", "claude") == "a"

    beat(hub, "pod-1", {"slots": [], "sessions": {}})

    assert set(stored(hub)["hives"]) == {"one/pod-0"}
    hub.acting = "pod-0"
    assert hub.remote.take("second", "claude") == "a"


@pytest.mark.feature("hive-pod-parts")
def test_a_pod_that_lost_the_account_keeps_it_closed_while_it_holds_a_seat(hub: SimpleNamespace) -> None:
    assert hub.remote.take("first", "claude") == "a"

    beat(hub, "pod-0", {"slots": [], "sessions": {}}, "first")

    assert stored(hub)["hives"]["one/pod-0"]["cap"] == 0


@pytest.mark.feature("hive-pod-parts")
def test_only_the_pod_that_runs_an_agent_renews_its_seat(hub: SimpleNamespace) -> None:
    assert hub.remote.take("first", "claude") == "a"
    until = 1000 + account_slots.TTL_MS

    hub.now += 10
    beat(hub, "pod-1", reading(cap=3))
    assert stored(hub)["holders"]["first"] == {"hive": "one", "member": "pod-0", "expires_ms": until}
    beat(hub, "pod-0", reading(cap=3), "first")
    assert stored(hub)["holders"]["first"]["expires_ms"] == until + 10


@pytest.mark.feature("hive-pod-parts")
@pytest.mark.parametrize("off", ["hive", "hub"])
def test_the_switch_off_on_either_side_keeps_one_row_for_the_hive(
    hub: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, off: str
) -> None:
    monkeypatch.setenv(pod_identity.SETTING, "false")
    sent: list[dict[str, Any]] = []
    ask = hub.remote.ask

    def asked(request: dict[str, Any]) -> Any:
        sent.append(request)
        return ask({**request, "member": "pod-0"} if off == "hub" else request)

    hub.remote.ask = asked

    assert hub.remote.take("first", "claude") == "a"
    hub.remote.heartbeat(reading(cap=3), {"first": WORKING})

    assert not any("member" in request for request in sent)
    assert set(stored(hub)["hives"]) == {"one"}
    assert set(stored(hub)["holders"]["first"]) == {"hive", "expires_ms"}
