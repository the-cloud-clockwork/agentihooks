"""The fresh session check of the lane cap answers no once the hub claim or the hive take counts no lane."""

import pytest

from scripts.feature_checks import lane_cap
from scripts.hive import lane_places, lanes
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit

UNCAPPED = lane_places.Places("ci", 2, None)


@pytest.mark.feature("hub-admission-lane-cap")
def test_the_registered_check_passes_on_the_code_as_it_is() -> None:
    assert fresh_proof.CHECKS["lane-cap-at-hub-claim"] is lane_cap.holds
    assert lane_cap.holds() is True


@pytest.mark.feature("hub-admission-lane-cap")
def test_the_check_fails_once_the_hub_counts_no_lane(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lane_places, "read", lambda *_args: UNCAPPED)
    assert lane_cap.holds() is False


@pytest.mark.feature("hive-take-lane-cap")
def test_the_check_fails_once_the_hive_counts_no_lane(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lanes.HiveCount, "places", lambda *_args: UNCAPPED)
    assert lane_cap.holds() is False
