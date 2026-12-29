from typing import Any

from scripts import seat_priority


class Unguarded:
    def reserve(self, commands: Any) -> None:
        # ruleid: feature-seat-priority-one-order
        commands.zadd("hive", {"worker": 1})


class Guarded:
    def reserve(self, commands: Any, request: Any, resource: Any) -> None:
        decision = seat_priority.decide(commands, request, resource, now_ms=1000)
        if not decision.allowed:
            return None
        # ok: feature-seat-priority-one-order
        commands.zadd("hive", {"worker": 1})

class Ignored:
    def reserve(self, commands: Any, request: Any, resource: Any) -> None:
        decision = seat_priority.decide(commands, request, resource, now_ms=1000)
        # ruleid: feature-seat-priority-one-order
        commands.zadd("hive", {"worker": 1})
