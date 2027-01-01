from typing import Any, cast
from unittest.mock import patch

import pytest

from scripts.ci_lab import queue
from scripts.feature_checks import lab_cold_load
from scripts.swarm import fresh_proof


def _full(jobs: queue.Queue) -> dict[str, int]:
    raw = cast(Any, jobs)
    return {name: job.requirement.slots for name, job in raw._keep(*raw._order()).items()}


@pytest.mark.feature("lab-pending-slots-cold-read")
def test_the_cold_check_rejects_full_reads_missing_slots_and_wrong_order() -> None:
    check = fresh_proof.CHECKS["lab-pending-slots-cold-read"]
    assert check is lab_cold_load.counted
    assert check()
    with patch.object(queue.Queue, "pending_slots", _full):
        assert not check()
    kept = queue.Queue.pending_slots

    def missing(jobs: queue.Queue) -> dict[str, int]:
        return dict(list(kept(jobs).items())[1:])

    def reversed_order(jobs: queue.Queue) -> dict[str, int]:
        return dict(reversed(list(kept(jobs).items())))

    def wrong_slots(jobs: queue.Queue) -> dict[str, int]:
        return {name: slots + 1 for name, slots in kept(jobs).items()}

    for wrong in (missing, reversed_order, wrong_slots):
        with patch.object(queue.Queue, "pending_slots", wrong):
            assert not check()
