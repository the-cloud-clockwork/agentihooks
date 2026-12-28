"""Live check that the installed record store, which the CI lab's queue writes through, sends a step of one record
without a batch and a step of several as one batch, asked over a connection in memory."""

import asyncio
from types import SimpleNamespace
from typing import Any, cast

GUARD = {"Nats-Expected-Last-Subject-Sequence": "7"}


def _sent(count: int) -> list[dict[str, str]]:
    """The headers of each message the installed store sends for a step of count records."""
    from scripts.inbox.records import Records

    sent = list[dict[str, str]]()

    async def publish(_subject: str, _data: bytes, headers: dict[str, str]) -> None:
        sent.append(headers)

    async def request(_subject: str, _data: bytes, timeout: float, headers: dict[str, str]) -> SimpleNamespace:
        sent.append(headers)
        return SimpleNamespace(data=b'{"seq": 8}')

    connection = SimpleNamespace(publish=publish, request=request)
    owner = SimpleNamespace(_bus=SimpleNamespace(_nc=connection))
    messages = [(f"record.{number}", b"text", GUARD) for number in range(count)]
    asyncio.run(cast(Any, Records)._batch(owner, messages, "step"))
    return sent


def plain() -> bool:
    """Whether one record goes out alone with the guard of the record it replaces, and two go as one batch."""
    return _sent(1) == [GUARD] and [headers.get("Nats-Batch-Commit") for headers in _sent(2)] == [None, "1"]
