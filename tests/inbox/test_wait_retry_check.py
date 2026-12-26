"""The fresh session check of the inbox wait answers no once a missed answer ends the wait or reads as no mail."""

from collections.abc import Callable
from unittest.mock import patch

import pytest

from scripts.feature_checks import inbox_wait_retry
from scripts.inbox import receive
from scripts.inbox.store import InboxStore, Item
from scripts.storage.errors import StoreGone, StoreSilent
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit
RECEIVE = receive.receive


def ends_at_the_first_miss(store: InboxStore, me: str, timeout: float) -> list[Item]:
    return RECEIVE(store, me, 0)


def reads_a_silent_store_as_no_mail(store: InboxStore, me: str, timeout: float) -> list[Item]:
    try:
        return RECEIVE(store, me, timeout)
    except (StoreGone, StoreSilent):
        return []


@pytest.mark.feature("inbox-wait-tries-again")
@pytest.mark.parametrize("broken", [ends_at_the_first_miss, reads_a_silent_store_as_no_mail])
def test_the_check_fails_once_a_missed_answer_ends_the_wait_or_reads_as_no_mail(
    broken: Callable[[InboxStore, str, float], list[Item]],
) -> None:
    assert fresh_proof.CHECKS["inbox-wait-tries-again"] is inbox_wait_retry.goes_on
    assert inbox_wait_retry.goes_on() is True
    with patch.object(receive, "receive", broken):
        assert inbox_wait_retry.goes_on() is False
