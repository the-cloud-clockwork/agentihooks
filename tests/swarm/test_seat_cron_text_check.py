"""The live check of repeated cron texts answers no once a repeat is whole again or a compaction keeps the line."""

import pytest

from scripts.feature_checks import seat_cron_text
from scripts.inbox import cron_text
from scripts.inbox.store import InboxStore, Item
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("seat-cron-text-once")
def test_the_registered_check_sees_a_whole_text_then_its_line() -> None:
    assert fresh_proof.CHECKS["seat-cron-text-once"] is seat_cron_text.once
    assert seat_cron_text.once()


@pytest.mark.feature("seat-cron-text-once")
def test_the_registered_check_fails_once_every_firing_is_whole(monkeypatch: pytest.MonkeyPatch) -> None:
    def whole(store: InboxStore, item: Item) -> Item:
        return item

    monkeypatch.setattr(cron_text, "shown", whole)
    assert not seat_cron_text.once()


@pytest.mark.feature("seat-cron-text-once")
def test_the_registered_check_fails_once_a_compaction_keeps_the_line(monkeypatch: pytest.MonkeyPatch) -> None:
    def kept(store: InboxStore) -> None:
        return None

    monkeypatch.setattr(cron_text, "forget", kept)
    assert not seat_cron_text.once()
