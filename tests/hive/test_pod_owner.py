"""Which pod of a hive may act on an agent, with the pod identity switch on and off."""

from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.hive import pod_identity, pod_owner, registry

pytestmark = pytest.mark.unit
HIVE, NOW = "hive-a", 1_793_166_000_000


@pytest.fixture
def redis(monkeypatch: pytest.MonkeyPatch) -> Any:
    """A hive of which this process is pod-0, with pod-1 beating at the edge of its live window."""
    from tests.store_double import StoreDouble

    monkeypatch.setenv("AGENTIHOOKS_STATE_BACKEND", "redis")
    monkeypatch.setenv(pod_identity.SETTING, "true")
    monkeypatch.setattr(registry, "member_name", lambda: "pod-0")
    monkeypatch.setattr(registry, "wall_ms", lambda: NOW)
    client = StoreDouble()
    registry.beat(client, HIVE, {"heartbeat_at": NOW})
    registry.join(client, HIVE, "pod-1", NOW - registry.LIVE_MS)
    registry.join(client, HIVE, "pod-0", NOW)
    return client


def finds(name: str | None, ok: bool = True) -> Any:
    return SimpleNamespace(find=Mock(return_value=SimpleNamespace(ok=ok, value=name)))


@pytest.mark.feature("hive-pod-owner-acts")
def test_a_sibling_counts_until_its_heartbeat_leaves_the_live_window(
    redis: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert pod_owner.siblings(redis, HIVE) == {"pod-1"}
    assert not pod_owner.alone(redis, HIVE)
    assert pod_owner.siblings(redis, "hive-unknown") == set()
    assert pod_owner.siblings(None, HIVE) == set()

    monkeypatch.setattr(registry, "wall_ms", lambda: NOW + 1)
    assert pod_owner.siblings(redis, HIVE) == set()
    assert pod_owner.alone(redis, HIVE)


@pytest.mark.feature("hive-pod-owner-acts")
@pytest.mark.parametrize(
    ("member", "runtime", "expected"),
    [
        ("pod-1", finds("agent"), True),
        ("pod-0", finds(None), False),
        ("pod-gone", finds(None), False),
        ("", finds("agent"), False),
        ("", finds(None), True),
        ("", finds("agent", ok=False), True),
    ],
)
def test_an_agent_is_elsewhere_when_a_live_sibling_owns_it_or_may(
    redis: Any, member: str, runtime: Any, expected: bool
) -> None:
    assert pod_owner.elsewhere(redis, HIVE, member, runtime, "agent") is expected


@pytest.mark.feature("hive-pod-owner-acts")
def test_a_pod_alone_in_its_hive_owns_an_agent_no_record_places(redis: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(registry, "wall_ms", lambda: NOW + 1)

    assert pod_owner.elsewhere(redis, HIVE, "", finds(None), "agent") is False


@pytest.mark.feature("hive-pod-owner-acts")
@pytest.mark.parametrize(
    ("kept", "asking", "expected"),
    [
        ({"hive": HIVE, "member": "pod-0"}, {"hive": HIVE, "member": "pod-0"}, True),
        ({"hive": HIVE, "member": "pod-0"}, {"hive": HIVE, "member": "pod-1"}, False),
        ({"hive": HIVE, "member": "pod-0"}, {"hive": HIVE}, False),
        ({"hive": HIVE}, {"hive": HIVE, "member": "pod-1"}, True),
        ({"hive": HIVE}, {"hive": "hive-b"}, False),
    ],
)
def test_what_is_kept_for_a_pod_is_asked_for_by_that_pod(
    redis: Any, kept: dict[str, str], asking: dict[str, str], expected: bool
) -> None:
    assert pod_owner.asked(kept, asking) is expected


@pytest.mark.feature("hive-pod-owner-acts")
def test_the_switch_off_leaves_one_hive_without_pods(redis: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    assert pod_owner.field("pod-0") == {"member": "pod-0"}
    assert pod_owner.field("") == {}

    monkeypatch.setenv(pod_identity.SETTING, "false")
    runtime = finds(None)
    assert pod_owner.field("pod-0") == {}
    assert pod_owner.alone(redis, HIVE)
    assert pod_owner.elsewhere(redis, HIVE, "pod-1", runtime, "agent") is False
    assert pod_owner.elsewhere(redis, HIVE, "", runtime, "agent") is False
    assert pod_owner.asked({"hive": HIVE, "member": "pod-0"}, {"hive": HIVE, "member": "pod-1"})
    runtime.find.assert_not_called()


@pytest.mark.feature("hive-pod-owner-acts")
@pytest.mark.parametrize("fault", ["", "acts for a sibling", "never settles", "always on"])
def test_the_fresh_session_check_fails_once_a_pod_acts_for_its_sibling_or_leaves_a_stop_forever(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    from scripts.feature_checks import hive_pod_owner
    from scripts.swarm import fresh_proof

    if fault == "acts for a sibling":
        monkeypatch.setattr(pod_owner, "elsewhere", lambda *args: False)
    if fault == "never settles":
        monkeypatch.setattr(pod_owner, "elsewhere", lambda *args: pod_identity.enabled())
    if fault == "always on":
        monkeypatch.setattr(pod_identity, "enabled", lambda *args: True)

    assert fresh_proof.CHECKS["hive-pod-owner-acts"] is hive_pod_owner.left_to_owner
    assert hive_pod_owner.left_to_owner() is not bool(fault)


@pytest.mark.feature("hive-one-pod-resume")
@pytest.mark.parametrize("fault", ["", "refuses", "takes a neighbour's agent", "ends it as lost"])
def test_the_fresh_session_check_fails_once_a_new_single_pod_resumes_nothing_or_a_pair_resumes_its_neighbour(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    from scripts.feature_checks import hive_pod_owner
    from scripts.swarm import fresh_proof

    if fault == "refuses":
        monkeypatch.setattr(pod_owner, "took_over", lambda *args: False)
    if fault == "takes a neighbour's agent":
        monkeypatch.setattr(pod_owner, "took_over", lambda *args: True)
    if fault == "ends it as lost":
        monkeypatch.setattr(pod_owner, "one_place", lambda *args: False)
        monkeypatch.setattr(pod_owner, "took_over", lambda redis, hive: pod_owner.alone(redis, hive))

    assert fresh_proof.CHECKS["hive-one-pod-resume"] is hive_pod_owner.one_pod_resume
    assert hive_pod_owner.one_pod_resume() is not bool(fault)
