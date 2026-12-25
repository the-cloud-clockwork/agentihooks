"""The fresh session check of the reply wait answers no once the wait reads only its own store or takes any id."""

import pytest

from scripts.feature_checks import reply_wait_stores
from scripts.inbox.store import InboxStore, Item
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("reply-wait-any-store")
def test_the_registered_check_passes_on_the_wait_as_it_is() -> None:
    assert fresh_proof.CHECKS["reply-wait-every-store"] is reply_wait_stores.found
    assert reply_wait_stores.found() is True


@pytest.mark.feature("reply-wait-any-store")
def test_the_check_fails_once_the_wait_reads_only_its_own_store(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(InboxStore, "locate_anywhere", InboxStore.locate)
    assert reply_wait_stores.found() is False


@pytest.mark.feature("reply-wait-any-store")
def test_the_check_fails_once_the_wait_takes_a_message_no_store_holds(monkeypatch: pytest.MonkeyPatch) -> None:
    def any_id(self: InboxStore, item_id: str) -> Item:
        return Item(item_id, "sender", "master@probe", "text", "pending", 1, 1)

    monkeypatch.setattr(InboxStore, "locate_anywhere", any_id)
    assert reply_wait_stores.found() is False
