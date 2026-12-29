"""The live check of the record sweep fails once a page of names waits for more than the leader held."""

from typing import Any
from unittest.mock import patch

import pytest

from scripts.events import nats_batch
from scripts.feature_checks import record_sweep_pages
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("swarm-record-sweep")
def test_the_record_sweep_check_fails_once_a_page_waits_for_more_than_the_leader_held() -> None:
    async def later(js: Any, stream: str) -> tuple[int, str]:
        return 5, "leader"

    assert fresh_proof.CHECKS["record-sweep-pages"] is record_sweep_pages.paged
    assert record_sweep_pages.paged()
    with patch.object(nats_batch, "newest", later):
        assert not record_sweep_pages.paged()


@pytest.mark.feature("swarm-record-sweep")
def test_the_record_sweep_check_fails_when_unused_parts_are_kept() -> None:
    from scripts.inbox import record_sweep

    with patch.object(record_sweep, "_unused", return_value=False):
        assert not record_sweep_pages.paged()
