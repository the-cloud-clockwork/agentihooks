"""The live check of the listed folders in the mutation statistics answers no once a listing counts from its text."""

import pytest

from scripts.ci_mutation.stats_cache import StatsInputs
from scripts.feature_checks import stats_folder_read
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("mutation-stats-listed-folders")
def test_the_registered_check_sees_only_the_lister_collected_again() -> None:
    assert fresh_proof.CHECKS["mutation-stats-count-read-folders"] is stats_folder_read.holds
    assert stats_folder_read.holds()


@pytest.mark.feature("mutation-stats-listed-folders")
def test_the_registered_check_fails_once_a_listing_counts_from_its_text(monkeypatch: pytest.MonkeyPatch) -> None:
    by_text = StatsInputs.discovery

    def ignoring(inputs: StatsInputs, sources: dict[str, str], reads: list[str] | None = None) -> str:
        return by_text(inputs, sources)

    monkeypatch.setattr(StatsInputs, "discovery", ignoring)
    assert not stats_folder_read.holds()
