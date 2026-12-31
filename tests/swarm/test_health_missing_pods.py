"""A hive that has had fewer live pods than it wants for ten minutes raises one finding until the pod is back."""

from typing import Any

import pytest

from scripts.hive import daemon, pod_identity, registry
from scripts.swarm import status
from scripts.swarm.health import missing_pods
from scripts.swarm.health.findings import MINUTE_MS
from tests.helpers.hive_pods import Pods

pytestmark = pytest.mark.unit
HIVE, NOW = "hive-a", 1_793_166_000_000


@pytest.fixture
def pods(monkeypatch: pytest.MonkeyPatch) -> Pods:
    from tests.store_double import StoreDouble

    monkeypatch.setenv(daemon.MEMBERS_ENV, "2")
    return Pods(monkeypatch, StoreDouble(), HIVE, NOW)


def beat(pods: Pods, *live: str) -> list[Any]:
    """One beat of each live pod, then the findings at that moment."""
    for pod in live:
        pods.acting = pod
        fields = {"heartbeat_at": pods.now, "beat_at": pods.now, **daemon.wanted_pods()}
        registry.beat(pods.redis, HIVE, fields)
        pods.beat(pod)
    return missing_pods.findings(registry.hives(pods.redis), pods.now)


def short(pods: Pods, lasting: int) -> list[Any]:
    """pod-0 beats alone every minute for ``lasting`` milliseconds."""
    end = pods.now + lasting
    while pods.now + MINUTE_MS < end:
        pods.now += MINUTE_MS
        beat(pods, "pod-0")
    pods.now = end
    return beat(pods, "pod-0")


@pytest.mark.feature("hive-missing-pod-finding")
def test_the_missing_pod_finding_opens_at_ten_minutes_and_closes_when_the_pod_is_back(pods: Pods) -> None:
    assert beat(pods, "pod-0", "pod-1") == []
    pods.now += registry.LIVE_MS + 1
    assert beat(pods, "pod-0") == []
    assert short(pods, missing_pods.MINUTES * MINUTE_MS - 1) == []

    [finding] = short(pods, 1)
    assert (finding.kind, finding.subject, finding.measure) == (missing_pods.KIND, HIVE, 10)
    assert "1 of its 2 pods" in finding.summary
    assert finding.evidence == ("live: pod-0",)

    assert beat(pods, "pod-1") == []


@pytest.mark.feature("hive-missing-pod-finding")
def test_a_hive_that_went_quiet_whole_is_left_to_the_quiet_hive_finding(pods: Pods) -> None:
    pods.now += registry.LIVE_MS + 1
    beat(pods, "pod-0")
    pods.now += registry.QUIET_MS

    assert missing_pods.findings(registry.hives(pods.redis), pods.now) == []


@pytest.mark.feature("hive-missing-pod-finding")
def test_a_hive_back_from_an_outage_counts_the_shortage_from_its_return(pods: Pods) -> None:
    pods.now += registry.LIVE_MS + 1
    beat(pods, "pod-0")
    pods.now += 60 * MINUTE_MS

    assert beat(pods, "pod-0") == []
    assert short(pods, missing_pods.MINUTES * MINUTE_MS - 1) == []
    assert len(short(pods, 1)) == 1


@pytest.mark.feature("hive-missing-pod-finding")
@pytest.mark.parametrize(
    ("setting", "wanted"),
    [
        ("2", {"members_wanted": 2}),
        ("1", {"members_wanted": 1}),
        ("", {"members_wanted": 1}),
        ("x", {"members_wanted": 1}),
    ],
)
def test_a_pod_names_how_many_pods_its_hive_wants_only_while_the_switch_is_on(
    pods: Pods, monkeypatch: pytest.MonkeyPatch, setting: str, wanted: dict[str, int]
) -> None:
    monkeypatch.setenv(daemon.MEMBERS_ENV, setting)
    assert daemon.wanted_pods() == wanted

    monkeypatch.delenv(daemon.MEMBERS_ENV)
    monkeypatch.delenv(pod_identity.SETTING)
    assert daemon.wanted_pods() == {"members_wanted": 1}

    monkeypatch.setenv(pod_identity.SETTING, "false")
    assert daemon.wanted_pods() == {}


@pytest.mark.feature("hive-missing-pod-finding")
def test_a_reader_with_the_switch_off_reports_no_missing_pod(pods: Pods, monkeypatch: pytest.MonkeyPatch) -> None:
    pods.now += registry.LIVE_MS + 1
    beat(pods, "pod-0")
    assert len(short(pods, missing_pods.MINUTES * MINUTE_MS)) == 1
    monkeypatch.setenv(pod_identity.SETTING, "false")

    assert missing_pods.findings(registry.hives(pods.redis), pods.now) == []


@pytest.mark.feature("hive-missing-pod-finding")
def test_swarm_status_carries_the_missing_pod_finding(pods: Pods, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm.store import RedisStore, SwarmConfig

    pods.now += registry.LIVE_MS + 1
    beat(pods, "pod-0")
    short(pods, missing_pods.MINUTES * MINUTE_MS)
    store: Any = RedisStore(pods.redis)
    store.create(SwarmConfig("sw", ".", 1, 0))
    monkeypatch.setattr(status, "now_ms", lambda: pods.now)

    found = status.findings(store, "sw", store.config("sw"), [], [])

    assert [row["subject"] for row in found if row["kind"] == missing_pods.KIND] == [HIVE]
