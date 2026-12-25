"""The fresh session check that a hive release started in the drain waits for the new worker."""

import pytest

from scripts.feature_checks import rollout_drain_wait
from scripts.hive import rollout
from scripts.swarm import fresh_proof


@pytest.mark.feature("hive-release-waits-for-the-drain")
def test_the_check_passes_on_the_code_a_hive_runs() -> None:
    assert fresh_proof.CHECKS["hive-release-waits-for-drain"]() is True


@pytest.mark.feature("hive-release-waits-for-the-drain")
def test_the_check_fails_when_the_release_judges_on_its_first_read(monkeypatch: pytest.MonkeyPatch) -> None:
    waits = rollout.wait_serving

    def at_once(api: rollout.Kubernetes, namespace: str, deployments: str, seconds: float) -> list[rollout.Json]:
        return waits(api, namespace, deployments, 0)

    monkeypatch.setattr(rollout, "wait_serving", at_once)
    assert rollout_drain_wait.waited_out() is False


@pytest.mark.feature("hive-release-waits-for-the-drain")
def test_the_check_fails_when_a_worker_that_never_serves_frees_the_lease(monkeypatch: pytest.MonkeyPatch) -> None:
    def never_judges(api: rollout.Kubernetes, namespace: str, deployments: str, seconds: float) -> list[rollout.Json]:
        return []

    monkeypatch.setattr(rollout, "wait_serving", never_judges)
    assert rollout_drain_wait.waited_out() is False
