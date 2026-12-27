"""A read of several pages sends no more of them once one page failed, and its caller gets that failure."""

import asyncio

import pytest

from scripts.feature_checks import failed_page_ends_read as check
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("failed-page-ends-record-read")
def test_a_read_sends_no_more_pages_once_one_failed_and_raises_that_failure() -> None:
    at_failure, later, failure = check.sent()
    assert 2 <= at_failure == later < check.PAGES
    assert failure == check.FAILURE
    assert fresh_proof.CHECKS["failed-page-ends-read"]()


@pytest.mark.feature("failed-page-ends-record-read")
def test_the_check_fails_once_the_other_pages_go_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(asyncio, "ensure_future", asyncio.shield)
    assert check.sent()[1:] == (check.PAGES, check.FAILURE)
    assert not check.ends()
