from types import ModuleType
from unittest.mock import patch

import pytest

from scripts.swarm import claim_order, dispatcher, fresh_proof, landed_piece_order_check, stall_watch


@pytest.mark.feature("landed-piece-order-and-stall")
def test_the_registered_check_exercises_all_three_dependency_decisions() -> None:
    assert fresh_proof.CHECKS["landed-piece-order"] is landed_piece_order_check.holds
    assert landed_piece_order_check.holds() is True


@pytest.mark.feature("landed-piece-order-and-stall")
@pytest.mark.parametrize(
    ("module", "name"), [(claim_order, "_unblocks"), (dispatcher, "_merged"), (stall_watch, "_waiting")]
)
@pytest.mark.parametrize("answer", [False, True])
def test_the_check_refuses_a_consumer_that_judges_every_dependency_alike(
    module: ModuleType, name: str, answer: bool
) -> None:
    with patch.object(module, name, return_value=answer):
        assert landed_piece_order_check.holds() is False
