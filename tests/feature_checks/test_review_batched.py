from collections.abc import Sequence
from importlib import import_module
from typing import Any

import pytest

from scripts.review import record
from scripts.swarm import fresh_proof


@pytest.mark.feature("review-batch-fresh-session-proof")
def test_the_registered_review_check_passes_and_restores_its_boundaries() -> None:
    review = import_module("scripts.tick.steps.review")
    original = review._bus, review._hub_bus, review.review_pass, record.groups_of

    assert fresh_proof.CHECKS["review-batched-reads"]()
    assert (review._bus, review._hub_bus, review.review_pass, record.groups_of) == original


@pytest.mark.feature("review-batch-fresh-session-proof")
def test_the_review_check_rejects_serial_group_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    def serial(store: Any, slug: str, heads: Sequence[str]) -> dict[str, record.Group | None]:
        return {head: record.group_of(store, slug, head) for head in dict.fromkeys(heads)}

    monkeypatch.setattr(record, "groups_of", serial)

    assert not fresh_proof.CHECKS["review-batched-reads"]()


@pytest.mark.feature("review-batch-fresh-session-proof")
def test_the_review_check_rejects_consuming_events_at_zero_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    review = import_module("scripts.tick.steps.review")

    def consumes(bus: Any, slug: str, doc: Any, ledger: Any, store: Any, state: Any) -> list[str]:
        return review.review_pass(bus, slug, doc, ledger, 0, store, state)

    monkeypatch.setattr(review, "review_close", consumes)

    assert not fresh_proof.CHECKS["review-batched-reads"]()
