"""The fresh session check of the list of another seat answers no once the list reads one store or shows a copy."""

import pytest

from scripts.feature_checks import seat_mail_stores
from scripts.inbox.store import InboxStore, Item
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("inbox-list-names-store")
def test_the_registered_check_passes_on_the_list_as_it_is() -> None:
    assert fresh_proof.CHECKS["another-seat-mail-stores"] is seat_mail_stores.named
    assert seat_mail_stores.named() is True


@pytest.mark.feature("inbox-list-names-store")
def test_the_check_fails_once_the_list_reads_only_its_own_store(monkeypatch: pytest.MonkeyPatch) -> None:
    def own(self: InboxStore, address: str) -> list[InboxStore]:
        return [self]

    monkeypatch.setattr(InboxStore, "holders", own)
    assert seat_mail_stores.named() is False


@pytest.mark.feature("inbox-list-names-store")
def test_the_check_fails_once_the_list_shows_the_copy_that_was_passed_on(monkeypatch: pytest.MonkeyPatch) -> None:
    def every(self: InboxStore, address: str, stores: list[InboxStore]) -> list[Item]:
        return [item for held in stores for item in held.mailbox(address)]

    monkeypatch.setattr(InboxStore, "mailbox_across", every)
    assert seat_mail_stores.named() is False
