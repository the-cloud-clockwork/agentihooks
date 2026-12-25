"""The fresh session check of a stop order during a ledger call answers no once the ledger client takes the stop for a
ledger error, or lets a refusal of the ledger out as an exit."""

import pytest

from scripts.feature_checks import ledger_stop_order
from scripts.swarm import fresh_proof

STOP_READ_AS_AN_ERROR = """
from scripts.swarm import ledger_client

real = ledger_client._failure
ledger_client._failure = lambda slug, stop: real(slug, SystemExit(str(stop.code)))
"""
REFUSAL_LET_OUT = """
from scripts.swarm import ledger_client


def let_out(slug, stop):
    raise stop


ledger_client._failure = let_out
"""


@pytest.mark.feature("ledger-client-keeps-stop-order")
def test_the_registered_check_ends_a_new_process_by_its_stop_signal() -> None:
    assert fresh_proof.CHECKS["ledger-stop-order-kept"] is ledger_stop_order.kept
    assert ledger_stop_order.kept() is True


@pytest.mark.feature("ledger-client-keeps-stop-order")
@pytest.mark.parametrize("broken", [STOP_READ_AS_AN_ERROR, REFUSAL_LET_OUT], ids=["stop-lost", "refusal-lost"])
def test_the_check_fails_once_the_ledger_client_mixes_up_a_stop_and_a_refusal(broken: str) -> None:
    assert ledger_stop_order.ended(broken + ledger_stop_order.PLAY) == 1
