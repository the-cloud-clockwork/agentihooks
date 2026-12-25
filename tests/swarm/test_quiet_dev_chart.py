"""The live check of the quiet dev publisher answers no once the publisher breaks its promise."""

from collections.abc import Callable
from datetime import datetime
from unittest.mock import patch

import pytest

from scripts import swarm_dev_images as images
from scripts.feature_checks import quiet_dev_chart
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


def _once(repository: str, head: str, now: Callable[[], datetime], sleep: Callable[[float], None]) -> None:
    images.publish(repository, now())
    images.publish_hive(repository, now())


def _ungraded(repository: str, history: list[str], last: images.Batch | None) -> str:
    return history[0]


@pytest.mark.feature("dev-chart-published-on-quiet-dev")
def test_the_quiet_dev_check_fails_once_the_publisher_does_not_wait_or_ignores_a_red_short_set() -> None:
    assert fresh_proof.CHECKS["quiet-dev-chart"] is quiet_dev_chart.published_once
    assert quiet_dev_chart.published_once()
    for name, wrong in (("follow", _once), ("newest_pair", _ungraded)):
        with patch.object(images, name, wrong):
            assert not quiet_dev_chart.published_once()
