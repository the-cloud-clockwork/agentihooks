"""The registered checks of the kept lab queue and of the load figures made from it fail once the lab reads the whole
queue again or trusts a lost connection."""

from unittest.mock import patch

import pytest

from scripts.ci_lab import queue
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


def _every_record(jobs: queue.Queue) -> dict[str, int]:
    return {job: slots for job, (slots, _) in jobs.slots(jobs.pending()).items()}


@pytest.mark.feature("lab-load-reads-changes")
def test_the_load_check_fails_once_a_build_reads_every_unit_miscounts_or_trusts_a_lost_connection() -> None:
    check = fresh_proof.CHECKS["lab-load-reads-changes"]
    kept = queue.Queue.pending_slots
    assert check()
    with patch.object(queue.Queue, "pending_slots", _every_record):
        assert not check()
    with patch.object(queue.Queue, "pending_slots", lambda jobs: dict(list(kept(jobs).items())[1:])):
        assert not check()
    with patch.object(StoreClient, "cuts", return_value=0):
        assert not check()
