"""The fresh session check of a lost close answers no once a close is sent anew or a refusal loses its reason."""

import importlib
from collections.abc import Callable, Generator
from contextlib import contextmanager
from typing import Any
from unittest.mock import patch

import pytest

from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit
CHECK = "close-outcome-saved"


@contextmanager
def unnamed(operation: str) -> Generator[None]:
    yield


def reasonless(store: Callable[..., None]) -> Callable[..., None]:
    def stored(meta: dict[str, Any], operation_id: str, digest: str, results: dict[str, bool], *_: Any) -> None:
        store(meta, operation_id, digest, results)

    return stored


@pytest.mark.feature("unanswered-close-settled")
def test_the_check_fails_once_a_close_is_sent_anew_or_a_refusal_loses_its_reason() -> None:
    check = importlib.import_module("scripts.feature_checks.close_outcome_saved")
    client = importlib.import_module("scripts.swarm.ledger_client")
    receipts = importlib.import_module("scripts.swarm_ledger.api.receipts")
    assert fresh_proof.CHECKS[CHECK] is check.settled
    assert check.settled() is True
    with patch.object(client, "sent_as", unnamed):
        assert check.settled() is False
    with patch.object(receipts, "store", reasonless(receipts.store)):
        assert check.settled() is False
