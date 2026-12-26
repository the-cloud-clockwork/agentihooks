"""The swarm store's atomic changes of several keys, each one step on NATS records."""

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from scripts.inbox.record_step import step

if TYPE_CHECKING:
    from scripts.inbox.record_store import Commands


def retire_row(client: Any, parts: Sequence[str], history: str, name: str, previous: str, row: str, kept: int) -> bool:
    """Take name out of every hash of parts and add row to history, if the first hash still holds previous for it."""

    def body(commands: "Commands") -> int:
        if (commands.hget(parts[0], name) or "") != previous:
            return 0
        if row:
            commands.rpush(history, row)
            commands.ltrim(history, -kept, -1)
        for part in parts:
            commands.hdel(part, name)
        return 1

    return bool(step(client, body, (*parts, history)))
