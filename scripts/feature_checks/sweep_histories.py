"""Live check that the installed inbox code reads the histories of a seat's messages together and finds the last receiver
of a message past an event noted since, in the exits sweep, in a redirect and in a return to the pool."""

import json
from typing import Any
from unittest.mock import MagicMock, Mock, patch

SEAT = "slave@probe"
NAME = "slave@abcdef-0001"
HISTORY = [{"by": NAME, "state": "read"}, {"by": "swarm", "event": "escalated_master"}]


def _swept() -> bool:
    """Whether eight messages the live slave took cost one read of histories and stay as they are."""
    from scripts.inbox import exits
    from scripts.inbox.store import Item

    def histories(item_ids: list[str]) -> dict[str, list[dict[str, str]]]:
        return dict.fromkeys(item_ids, HISTORY)

    inbox: Any = MagicMock()
    inbox.quiet.return_value = set[str]()
    inbox.open_items.return_value = [Item(str(n), "operator", SEAT, "probe", "read", 1, 1) for n in range(8)]
    inbox.histories.side_effect = histories
    inbox.history.return_value = HISTORY
    inbox.seats.exits.return_value = {}
    settle: Any = exits
    settle._settle_seat_notices(inbox, {SEAT}, {NAME})
    asked = inbox.histories.call_count + inbox.history.call_count
    return asked == 1 and not inbox.settle.called and not inbox.redirect.called


def _moved() -> bool:
    """Whether a redirect and a return to the pool both know the receiver of a message an event was noted on since."""
    from scripts.inbox.store import POOL_HOLDER, InboxStore, Item

    row = {"id": "probe", "sender": "swarm", "address": SEAT, "text": "probe", "state": "read", POOL_HOLDER: SEAT}
    redis: Any = MagicMock()
    pipe = redis.pipeline.return_value.__enter__.return_value
    pipe.hgetall.return_value = {**row, "created_at": "1", "updated_at": "1"}
    pipe.lrange.return_value = [json.dumps(entry) for entry in HISTORY]
    back = Mock(return_value=Item("probe", "swarm", SEAT, "probe", "pending", 1, 1))
    with patch.multiple(InboxStore, _redirect_open=back, _stage_pool_return=back):
        inbox = InboxStore(redis, world="probe")
        moved = inbox.redirect("probe", "swarm", SEAT, "probe", "", NAME)
        return moved is not None and inbox.return_to_pool("probe", SEAT, NAME) is not None


def past_events() -> bool:
    return _swept() and _moved()
