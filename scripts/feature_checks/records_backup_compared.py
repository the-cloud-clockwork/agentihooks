"""Live check that the comparison both backups share sees a record that a copy lacks, played on a made up stream. No
connection is opened."""

import asyncio
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

STREAM = "KV_probe"
READ, WRITTEN_SINCE = 5, 2


def told() -> bool:
    """Whether a copy that lacks one record of the range it read is told from a whole one, while the stream grew."""
    from scripts.swarm_v2 import backup_jetstream

    last = READ + WRITTEN_SINCE
    state = SimpleNamespace(messages=last, first_seq=1, last_seq=last)

    async def info(name: str) -> SimpleNamespace:
        return SimpleNamespace(state=state)

    def counts(stored: list[int]) -> tuple[int, int]:
        js: Any = SimpleNamespace(stream_info=info)
        return asyncio.run(backup_jetstream.compared(js, STREAM, cast(Any, state), stored, READ))

    whole = list(range(1, READ + 1))
    with patch.object(backup_jetstream, "LAG_S", 0):
        return counts(whole) == (READ, READ) and counts([one for one in whole if one != 3]) == (READ - 1, READ)
