from unittest.mock import patch

import pytest

from scripts.handoff import transfers
from scripts.inbox import records
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit

NAME = "transfers-prune-ended"


@pytest.mark.feature("transfers-prune-ended-check")
def test_the_registered_check_passes_and_asks_no_live_store() -> None:
    with patch("scripts.swarm.store.redis_client", side_effect=AssertionError):
        assert fresh_proof.CHECKS[NAME]() is True


@pytest.mark.feature("transfers-prune-ended-check")
def test_the_check_fails_on_the_batch_the_store_refused() -> None:
    with patch.object(transfers, "PRUNE_BATCH", 500):
        assert fresh_proof.CHECKS[NAME]() is False
        with patch.object(records, "BATCH_LIMIT", 3000):
            assert fresh_proof.CHECKS[NAME]() is True


@pytest.mark.feature("transfers-prune-ended-check")
def test_the_check_fails_when_nothing_is_pruned() -> None:
    with patch.object(transfers, "prune", return_value=[]):
        assert fresh_proof.CHECKS[NAME]() is False


@pytest.mark.feature("transfers-prune-ended-check")
def test_the_check_fails_when_a_retained_row_is_pruned() -> None:
    with patch.object(transfers, "PRUNE_AFTER_MS", -1):
        assert fresh_proof.CHECKS[NAME]() is False
