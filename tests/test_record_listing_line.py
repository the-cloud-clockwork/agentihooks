"""A store listing nobody answers is named by the check of a fresh session, and the check fails without the line."""

import logging

import pytest

from scripts.feature_checks import record_listing_line as check
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("record-listing-line-check")
def test_only_the_listing_nobody_answers_leaves_a_line() -> None:
    (row,) = check.lines(check.SILENT)
    assert (row["stream"], row["replies"], row["outcome"]) == ("KV_check", 0, "TimeoutError")
    assert check.lines(check.ANSWERED) == check.lines(check.EMPTY) == []
    assert fresh_proof.CHECKS["record-listing-line"]()


@pytest.mark.feature("record-listing-line-check")
def test_the_check_fails_once_the_line_is_gone(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(logging.Logger, "warning", lambda *said: None)
    assert not check.named()
