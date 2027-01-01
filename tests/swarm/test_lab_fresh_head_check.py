"""The registered check of a fresh head fails once the worker stops waiting for the node mirror's refresh, or waits for
more refreshes than the two a head needs at most."""

from unittest.mock import patch

import pytest

from scripts.ci_lab import executors
from scripts.feature_checks import lab_fresh_head
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("lab-fresh-head-waits-for-mirror")
def test_the_fresh_head_check_fails_once_the_worker_stops_waiting_or_waits_without_a_refresh() -> None:
    check = lab_fresh_head.waited
    assert fresh_proof.CHECKS["lab-fresh-head-waits-for-mirror"] is check
    assert check()
    with patch.object(executors, "REFRESH_TRIES", 0):
        assert not check()
    with patch.object(executors, "REFRESH_TRIES", 5):
        assert not check()
