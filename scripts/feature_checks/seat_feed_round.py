"""Live check that a round of the inbox seat feed asks once which seat its agent holds, asked of the installed feed over
an in memory bus that holds several messages."""

from typing import Any, cast
from unittest.mock import MagicMock

SEAT = "eng-1@probe"
NEXT = "eng-2@probe"
MAIL = 5


def _asks(settles_first: bool) -> tuple[list[int], int]:
    """How often each of three rounds asked for the seat, the last one after the agent moved to another seat, and how
    many messages the feed then held."""
    from scripts.events import memory
    from scripts.events.bus import Bus
    from scripts.events.config import BusConfig
    from scripts.inbox.bus import Message, SeatFeed, SeatInbox
    from scripts.inbox.store import Item

    shared = cast(Bus, memory.open_bus(BusConfig()))
    mail = SeatInbox(shared, "probe")
    for number in range(MAIL):
        mail.send(SEAT, Message(f"held-{number}", "swarm", "probe"))
    mail.send(NEXT, Message("moved", "swarm", "probe"))
    store: Any = MagicMock()
    store.get.return_value = Item("probe", "swarm", SEAT, "probe", "pending", 1, 1)
    asked: list[str] = []
    rounds: list[int] = []

    def seat() -> str:
        asked.append(SEAT if len(rounds) < 2 else NEXT)
        return asked[-1]

    feed = SeatFeed(lambda: shared, store, "probe", "probe", seat=seat)
    for _ in range(3):
        asked.clear()
        if settles_first:
            feed.settle()
        feed.wait(0)
        if not settles_first:
            feed.settle()
        rounds.append(len(asked))
    return rounds, len(feed.held)


def once() -> bool:
    """Whether each round asks once in either order, and a round after a change of seat takes the mail of the new one."""
    return all(_asks(settles_first) == ([1, 1, 1], MAIL + 1) for settles_first in (True, False))
