"""The fresh session check of a two pod hive passes on the installed rollout gate and fails once the gate is wrong."""

from dataclasses import replace
from typing import Any

import pytest

from scripts.feature_checks import rollout_two_pods
from scripts.hive import rollout
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("hive-two-pods")
def test_the_registered_two_pod_check_passes_on_the_gate_as_it_is() -> None:
    assert fresh_proof.CHECKS["rollout-two-pods"] is rollout_two_pods.waits_for_both
    assert rollout_two_pods.waits_for_both() is True


@pytest.mark.feature("hive-two-pods")
def test_the_two_pod_check_fails_once_a_pod_of_the_old_release_frees_the_lease(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def careless(*args: Any) -> dict[str, int]:
        return {"worker-0/a": 0, "worker-1/b": 0}

    monkeypatch.setattr(rollout, "member_reading", careless)
    assert rollout_two_pods.waits_for_both() is False


@pytest.mark.feature("hive-two-pods")
def test_the_two_pod_check_fails_once_the_lease_is_as_short_as_for_one_pod(monkeypatch: pytest.MonkeyPatch) -> None:
    acquire = rollout.acquire

    def short(*args: Any, hive: rollout.Hive, **kwargs: Any) -> None:
        acquire(*args, hive=replace(hive, lease_seconds=rollout.LEASE_SECONDS), **kwargs)

    monkeypatch.setattr(rollout, "acquire", short)
    assert rollout_two_pods.waits_for_both() is False


@pytest.mark.feature("hive-two-pods")
def test_the_two_pod_check_fails_once_the_gate_never_frees_the_lease(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*args: Any) -> dict[str, int]:
        raise rollout.ProbeFailed(rollout.PROBE_FAILED)

    monkeypatch.setattr(rollout, "member_reading", refuse)
    assert rollout_two_pods.waits_for_both() is False
