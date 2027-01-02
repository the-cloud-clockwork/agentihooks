"""Live check that a swarm deleted and opened again is read through a reader of its own, asked of the installed merged
reader with two event logs in memory."""

import weakref
from types import SimpleNamespace
from typing import cast

from scripts.events.bus import Consumer, Delivery, EventLog


class _Log:
    def __init__(self, *deliveries: Delivery) -> None:
        self._deliveries = list(deliveries)

    def consumer(self, *_: object) -> Consumer:
        def pull(batch: int, timeout_ms: int) -> list[Delivery]:
            return self._deliveries[:batch]

        return cast(Consumer, SimpleNamespace(fetch=pull, ready=pull))


def own_reader() -> bool:
    """Whether the deleted log is still held when its replacement is made, so the two never share the address readers
    are kept by, and the next round returns the event of the replacement."""
    from scripts.events import scope

    event = cast(Delivery, object())
    logs = [_Log()]
    consumer = scope.MergedConsumer(lambda: cast(list[EventLog], logs), "reopened-swarm-proof", "swarm.>", None)
    if consumer.fetch(1, 20):
        return False
    deleted = weakref.ref(logs.pop())
    held = deleted() is not None
    logs.append(_Log(event))
    return held and consumer.fetch(1, 20) == [event]
