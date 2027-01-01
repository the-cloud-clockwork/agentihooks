"""Two pods of one hive publish one headroom reading: each measures itself, the reading adds the pods up."""

import json
from pathlib import Path
from typing import Any

import pytest

from scripts.hive import headroom, parts, pod_identity
from tests.helpers.hive_pods import Pods

pytestmark = pytest.mark.unit
HIVE, NOW = "hive", 1_793_166_000_000
NODE = {"cpus": 16, "load5": 2.0, "available_mb": 40_000, "total_mb": 64_000}


@pytest.fixture
def pods(monkeypatch: pytest.MonkeyPatch) -> Pods:
    from tests.store_double import StoreDouble

    return Pods(monkeypatch, StoreDouble(), HIVE, NOW)


def reading(usec: int, agents: int, at: int = NOW, **fields: Any) -> dict[str, Any]:
    pod = {"pod_total_mb": 8_000, "pod_available_mb": 5_000, "pod_cpus": 4.0, "pod_cpu_request": 2.0}
    named = {"claude": [f"engineer@{usec}"] * agents, "codex": []}
    counts = {"agents": {"claude": agents, "codex": 0}, "sessions": named}
    return {**NODE, **pod, "pod_cpu_usec": usec, **counts, "measured_at": at, **fields}


def publish(pods: Pods, pod: str, monkeypatch: pytest.MonkeyPatch, own: dict[str, Any] | None) -> list[Any]:
    """Publishes ``own`` as ``pod`` and returns the earlier readings the measurement was given."""
    seen: list[Any] = []

    def measure(now_ms: int, proc: Path, previous: dict[str, Any] | None) -> dict[str, Any] | None:
        seen.append(previous)
        return own

    pods.acting = pod
    monkeypatch.setattr(headroom, "measure", measure)
    headroom.publish(pods.redis, HIVE, NOW)
    return seen


def held(pods: Pods) -> dict[str, Any]:
    return json.loads(pods.redis.get(headroom.key(HIVE)))


@pytest.mark.feature("hive-pod-parts")
def test_the_load_is_never_computed_from_the_siblings_counter(pods: Pods, monkeypatch: pytest.MonkeyPatch) -> None:
    first, second = reading(7_000_000, 1), reading(9, 2)
    publish(pods, "pod-0", monkeypatch, first)

    assert publish(pods, "pod-1", monkeypatch, second) == [None]
    assert publish(pods, "pod-0", monkeypatch, first) == [first]
    assert headroom.earlier(pods.redis, HIVE, NOW) == first
    assert headroom.earlier(pods.redis, HIVE, NOW + headroom.STALE_MS + 1) is None


@pytest.mark.feature("hive-pod-parts")
def test_pod_figures_add_up_and_node_figures_count_once(pods: Pods, monkeypatch: pytest.MonkeyPatch) -> None:
    publish(pods, "pod-0", monkeypatch, reading(1, 1, pod_load=1.5))
    publish(pods, "pod-1", monkeypatch, reading(2, 2, pod_load=0.5, pod_available_mb=1_000))

    assert held(pods) == {
        **NODE,
        "pod_total_mb": 16_000,
        "pod_available_mb": 6_000,
        "pod_cpus": 8.0,
        "pod_cpu_request": 4.0,
        "pod_load": 2.0,
        "agents": {"claude": 3, "codex": 0},
        "sessions": {"claude": ["engineer@1", "engineer@2", "engineer@2"], "codex": []},
        "measured_at": NOW,
    }
    assert pods.redis.pttl(headroom.key(HIVE)) <= headroom.STALE_MS


@pytest.mark.feature("hive-answers-unnamed-session")
def test_the_addresses_of_every_pod_are_listed_once(pods: Pods, monkeypatch: pytest.MonkeyPatch) -> None:
    publish(pods, "pod-0", monkeypatch, reading(1, 1, addresses=["id-1", "id-2"]))
    publish(pods, "pod-1", monkeypatch, reading(2, 1, addresses=["id-0", "id-2"]))

    assert held(pods)["addresses"] == ["id-0", "id-1", "id-2"]


@pytest.mark.feature("hive-pod-parts")
def test_a_figure_one_pod_has_not_read_yet_is_left_out(pods: Pods, monkeypatch: pytest.MonkeyPatch) -> None:
    publish(pods, "pod-0", monkeypatch, reading(1, 1, pod_load=1.5, used_cpus5=3.0))
    publish(pods, "pod-1", monkeypatch, reading(2, 0))

    whole = held(pods)
    assert "pod_load" not in whole
    assert whole["used_cpus5"] == 3.0


@pytest.mark.feature("hive-pod-parts")
def test_a_stale_part_and_the_part_of_a_dead_pod_are_not_counted(pods: Pods, monkeypatch: pytest.MonkeyPatch) -> None:
    old = reading(1, 5, at=NOW - headroom.STALE_MS - 1)
    pods.redis.set(parts.key(headroom.key(HIVE), "pod-1"), json.dumps(old))
    publish(pods, "pod-0", monkeypatch, reading(1, 1))
    assert held(pods)["agents"] == {"claude": 1, "codex": 0}

    pods.redis.set(parts.key(headroom.key(HIVE), "pod-1"), json.dumps(reading(1, 5)))
    pods.lose("pod-0")
    publish(pods, "pod-0", monkeypatch, reading(1, 1))
    assert held(pods)["agents"] == {"claude": 1, "codex": 0}


@pytest.mark.feature("hive-pod-parts")
def test_a_process_outside_the_hive_measures_against_the_reading_of_the_hive(
    pods: Pods, monkeypatch: pytest.MonkeyPatch
) -> None:
    publish(pods, "pod-0", monkeypatch, reading(1, 1))
    pods.acting = "controller"
    own = reading(5, 7)

    assert headroom.earlier(pods.redis, HIVE, NOW) == held(pods)
    assert headroom.shared(pods.redis, HIVE, own, NOW) is own


@pytest.mark.feature("hive-pod-parts")
def test_the_switch_off_publishes_one_reading_against_the_shared_one(
    pods: Pods, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(pod_identity.SETTING, "false")
    first, second = reading(7, 1), reading(9, 2)
    publish(pods, "pod-0", monkeypatch, first)

    assert publish(pods, "pod-1", monkeypatch, second) == [first]
    assert held(pods) == second
    assert headroom.earlier(pods.redis, HIVE, NOW) == second
    assert not [key for key in pods.redis.keys("*") if ":pod:" in key]
