"""Live check that a closing message is noted and that the hub's inbox wake poll then removes its send name and keeps its
receipt name, asked of the installed code over an in memory bus and a stand in for the message store."""

from typing import Any, cast
from unittest.mock import MagicMock, patch

SWARM, SEAT = "probe", "eng-1@probe"
CLOSED, OPEN = "closed", "open"


def _noted() -> bool:
    """Whether the step that closes a message notes it for the hub, and the one that opens it again takes the note back."""
    from scripts.inbox.store import CLOSED_NAMES, InboxStore, Item

    store, pipe = InboxStore(MagicMock(), world=""), MagicMock()
    item = Item(CLOSED, "sender", SEAT, "probe", "read", 1, 1)
    done = Item(CLOSED, "sender", SEAT, "probe", "done", 1, 2)
    with patch.object(store.pool, "stage_remove"):
        store.stage_move(pipe, item, done, "sender", False)
    store.stage_keep(pipe, CLOSED, SEAT)
    key, note = store.key(CLOSED_NAMES), f"{CLOSED}\n{SEAT}"
    added = [call.args[1] for call in pipe.zadd.call_args_list if call.args[0] == key]
    return [[*names] for names in added] == [[note]] and (key, note) in [call.args for call in pipe.zrem.call_args_list]


def _left() -> tuple[set[str], bool]:
    """The messages whose send name a poll leaves of a closed and an open one, both noted, and whether both
    receipts stay. A name that is held refuses its id for another text."""
    from scripts.events import memory
    from scripts.events.bus import Bus
    from scripts.events.config import BusConfig
    from scripts.hub import inbox_wake
    from scripts.inbox.bus import Message, SeatInbox, SentElsewhere
    from scripts.inbox.store import Gone, Item

    bus = cast(Bus, memory.open_bus(BusConfig()))
    mail = SeatInbox(bus, SWARM)
    reader = mail.consumer(SEAT, "probe")
    for item_id in (CLOSED, OPEN):
        mail.send(SEAT, Message(item_id, "sender", "probe"))
    receipts = [reader.confirm(receipt) for receipt in reader.fetch(2, 0)]

    def receiving(item_id: str) -> Item:
        if item_id == CLOSED:
            raise Gone(item_id)
        return Item(item_id, "sender", SEAT, "probe", "read", 1, 1)

    inbox: Any = MagicMock()
    inbox.redis.smembers.return_value = set()
    inbox.worlds.return_value = [inbox]
    inbox.closed_names.return_value = [(CLOSED, SEAT), (OPEN, SEAT)]
    inbox.receiving.side_effect = receiving
    with patch.object(inbox_wake, "InboxStore", return_value=inbox):
        inbox_wake.InboxWake(bus, store=MagicMock(), ledger=MagicMock(), herdr=MagicMock()).flush()
    kept: set[str] = set()
    for item_id in (CLOSED, OPEN):
        try:
            mail.send(SEAT, Message(item_id, "sender", "another text"))
        except SentElsewhere:
            kept.add(item_id)
    held = [mail.state.get(reader._key(item_id)) for item_id in (CLOSED, OPEN)]  # pyright: ignore[reportPrivateUsage]
    return kept, receipts == [True, True] and None not in held


def ended() -> bool:
    return _noted() and _left() == ({OPEN}, True)
