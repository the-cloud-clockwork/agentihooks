"""The fresh session check that a hive release frees the lease of an earlier one that lost its result."""

import pytest

from scripts.feature_checks import rollout_lost_result
from scripts.hive import rollout
from scripts.swarm import fresh_proof


@pytest.mark.feature("hive-release-heals-its-lost-result")
def test_the_check_passes_on_the_code_a_hive_runs() -> None:
    assert fresh_proof.CHECKS["hive-release-heals-lost-result"]() is True


@pytest.mark.feature("hive-release-heals-its-lost-result")
@pytest.mark.parametrize("alive", [True, False])
def test_the_check_fails_when_every_or_no_other_release_counts_as_alive(
    monkeypatch: pytest.MonkeyPatch, alive: bool
) -> None:
    def answered(api: rollout.Kubernetes, hive_namespace: str) -> bool:
        return alive

    monkeypatch.setattr(rollout, "other_release_alive", answered)
    assert rollout_lost_result.healed() is False


@pytest.mark.feature("hive-release-heals-its-lost-result")
def test_the_check_fails_when_a_failed_start_probe_is_healed_too(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rollout, "START_PROBE_FAILED_MARK", "another mark")
    assert rollout_lost_result.healed() is False
