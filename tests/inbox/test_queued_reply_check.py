"""The fresh session check of a queued reply answers no once a reply that landed is not found or a lost one is silent."""

from typing import Any

import pytest

from scripts.feature_checks import queued_reply_told
from scripts.inbox import outbox
from scripts.inbox.store import InboxStore
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("inbox-outbox-missing-message")
def test_the_registered_check_passes_on_the_replay_as_it_is() -> None:
    assert fresh_proof.CHECKS["queued-reply-told"] is queued_reply_told.told
    assert queued_reply_told.told() is True


@pytest.mark.feature("inbox-outbox-missing-message")
def test_the_check_fails_once_a_landed_reply_is_looked_for_in_one_store_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    def own_store_alone(store: InboxStore, item_id: str) -> Any:
        return store.get(item_id)

    monkeypatch.setattr(InboxStore, "locate_anywhere", own_store_alone)
    assert queued_reply_told.told() is False


@pytest.mark.feature("inbox-outbox-missing-message")
@pytest.mark.parametrize("step", ["_passed_on", "_tell_sender"])
def test_the_check_fails_once_a_lost_reply_reaches_neither_end(monkeypatch: pytest.MonkeyPatch, step: str) -> None:
    def silent(*_: object) -> bool:
        return False

    monkeypatch.setattr(outbox, step, silent)
    assert queued_reply_told.told() is False
