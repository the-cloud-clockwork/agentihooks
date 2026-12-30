"""The fresh session check of the host's answer says no once the answer is not shared or counts for too long."""

from collections.abc import Mapping
from unittest.mock import patch

import pytest

from hooks.context import host_masters
from scripts.feature_checks import host_answer
from scripts.routing import reservation
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("worker-goes-on-with-its-hosts-answer")
def test_the_registered_check_passes_on_the_installed_rule() -> None:
    assert fresh_proof.CHECKS["quota-host-answer"] is host_answer.quick
    assert host_answer.quick() is True


@pytest.mark.feature("worker-goes-on-with-its-hosts-answer")
def test_the_check_fails_once_the_answer_of_a_neighbour_is_not_used() -> None:
    with patch.object(host_masters, "newest", return_value=None):
        assert host_answer.quick() is False


@pytest.mark.feature("worker-goes-on-with-its-hosts-answer")
@pytest.mark.parametrize("counts_s", [20.0, 122.0])
def test_the_check_fails_once_an_answer_counts_shorter_or_longer(counts_s: float) -> None:
    newest = host_masters.newest

    def moved(harness: str, now: float, within: float, environ: Mapping[str, str]) -> frozenset[str] | None:
        return newest(harness, now, counts_s, environ)

    with patch.object(host_masters, "newest", moved):
        assert host_answer.quick() is False


@pytest.mark.feature("worker-goes-on-with-its-hosts-answer")
def test_the_check_fails_once_the_worker_line_moves() -> None:
    with patch.object(reservation, "WORKER_WEEK_LEFT", 60.0):
        assert host_answer.quick() is False
