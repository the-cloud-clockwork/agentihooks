"""The fresh session check of a stop order in the hub reconciler and the controller start check answers no once one of
them takes the stop for a failed ledger call, or lets a refusal of the ledger out as an exit."""

import pytest

from scripts.feature_checks import stop_order_places
from scripts.swarm import fresh_proof

HUB_STOP_LOST = """
from scripts.hub import reconciler

real = reconciler._unsettled


def lost(store, ledger, slug, skipped):
    try:
        yield from real(store, ledger, slug, skipped)
    except SystemExit:
        skipped[slug] = "lost"


reconciler._unsettled = lost
"""
HUB_REFUSAL_OUT = """
from scripts.hub import reconciler

reconciler._unsettled = lambda store, ledger, slug, skipped: ledger.tasks_where(slug)
"""
CONTROLLER_STOP_LOST = """
from scripts.swarm.store import SwarmError
from scripts.swarm_v2 import proof_swarm

real = proof_swarm._call


def lost(*args):
    try:
        return real(*args)
    except SystemExit as stop:
        raise SwarmError(f"the proof ledger route failed: {stop}")


proof_swarm._call = lost
"""
CONTROLLER_REFUSAL_OUT = """
from scripts.swarm_v2 import proof_swarm

proof_swarm._call = lambda action, *args: action(*args)
"""


@pytest.mark.feature("stop-order-ends-hub-and-controller")
def test_the_registered_check_ends_both_places_by_their_stop_signal() -> None:
    assert fresh_proof.CHECKS["stop-order-ends-hub-and-controller"] is stop_order_places.kept
    assert stop_order_places.kept() is True


@pytest.mark.feature("stop-order-ends-hub-and-controller")
@pytest.mark.parametrize(
    ("place", "broken", "code"),
    [
        ("hub", HUB_STOP_LOST, 0),
        ("hub", HUB_REFUSAL_OUT, 1),
        ("controller", CONTROLLER_STOP_LOST, 0),
        ("controller", CONTROLLER_REFUSAL_OUT, 1),
    ],
    ids=["hub-stop-lost", "hub-refusal-out", "controller-stop-lost", "controller-refusal-out"],
)
def test_the_check_fails_once_a_place_mixes_up_a_stop_and_a_refusal(place: str, broken: str, code: int) -> None:
    assert stop_order_places.ended(place, broken) == code
