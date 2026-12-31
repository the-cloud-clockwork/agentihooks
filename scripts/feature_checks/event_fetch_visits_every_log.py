from types import SimpleNamespace
from typing import cast
from unittest.mock import patch

from scripts.events import scope
from scripts.events.bus import Delivery, EventLog


def holds() -> bool:
    clock = SimpleNamespace(now=0.0)
    delivery = cast(Delivery, object())
    visits: list[str] = []

    def empty(batch: int, timeout_ms: int) -> list[Delivery]:
        visits.append("empty")
        clock.now += 0.021
        return []

    def ready(batch: int, timeout_ms: int) -> list[Delivery]:
        visits.append("ready")
        return [delivery]

    def empty_log(*_: object) -> SimpleNamespace:
        return SimpleNamespace(fetch=empty, ready=empty)

    def ready_log(*_: object) -> SimpleNamespace:
        return SimpleNamespace(fetch=ready, ready=ready)

    logs = cast(
        list[EventLog],
        [
            SimpleNamespace(consumer=empty_log),
            SimpleNamespace(consumer=ready_log),
        ],
    )
    consumer = scope.MergedConsumer(lambda: logs, "event-round-proof", "swarm.>", None)
    with patch.object(scope, "monotonic", lambda: clock.now):
        consumer.fetch(0, 0)
        return consumer.fetch(2, 20) == [delivery] and visits == ["empty", "ready"]
