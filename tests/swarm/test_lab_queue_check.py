"""The registered check of the kept lab queue fails once the lab reads the whole queue again or trusts a lost connection."""

from unittest.mock import patch

import pytest

from scripts.inbox import record_store
from scripts.inbox.record_client import StoreClient
from scripts.swarm import fresh_proof


@pytest.mark.feature("lab-queue-reads-changes")
def test_the_kept_queue_check_fails_once_an_ask_reads_everything_or_a_lost_connection_reads_little() -> None:
    check = fresh_proof.CHECKS["lab-queue-reads-changes"]
    assert check()
    with patch.object(record_store, "KEPT_READS", ("lrange", "hgetall")):
        assert not check()
    with patch.object(record_store.Copies, "older", return_value=None):
        assert not check()
    with patch.object(StoreClient, "cuts", return_value=0):
        assert not check()
