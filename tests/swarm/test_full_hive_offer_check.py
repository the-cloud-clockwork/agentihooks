"""The fresh session check of a full hive answers no once the spoke ignores the hive's max agents or never takes."""

import pytest

from scripts.hive import lanes, registry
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


@pytest.mark.feature("hive-spoke-leaves-offers-in-expert-room")
def test_the_registered_check_of_the_expert_room_passes_on_the_spoke_as_it_is() -> None:
    assert fresh_proof.CHECKS["expert-room-leaves-offers"] is full_hive_offer_check.expert_room_left
    assert full_hive_offer_check.expert_room_left() is True


@pytest.mark.feature("hive-spoke-leaves-offers-in-expert-room")
@pytest.mark.parametrize("kept", [0, 1])
def test_the_check_of_the_expert_room_fails_once_the_mark_is_ignored_or_never_ages(
    monkeypatch: pytest.MonkeyPatch, kept: int
) -> None:
    monkeypatch.setattr(registry, "slots_kept", lambda *_: kept)
    assert full_hive_offer_check.expert_room_left() is False
