"""The fresh session check of a full hive answers no once the spoke ignores the hive's max agents or never takes."""

import pytest

from scripts.hive import lanes
from scripts.hive.spoke import SlotsLeft
from scripts.swarm import fresh_proof, full_hive_offer_check

pytestmark = pytest.mark.unit


@pytest.mark.feature("hive-spoke-leaves-offers-at-its-cap")
def test_the_registered_check_passes_on_the_spoke_as_it_is() -> None:
    assert fresh_proof.CHECKS["full-hive-takes-no-offer"] is full_hive_offer_check.left_to_others
    assert full_hive_offer_check.left_to_others() is True


@pytest.mark.feature("hive-spoke-leaves-offers-at-its-cap")
@pytest.mark.parametrize("left", [None, SlotsLeft(0, 0, "none")])
def test_the_check_fails_once_every_hive_takes_or_none_does(
    monkeypatch: pytest.MonkeyPatch, left: SlotsLeft | None
) -> None:
    monkeypatch.setattr(lanes.HiveCount, "left", lambda *_: left)
    assert full_hive_offer_check.left_to_others() is False
