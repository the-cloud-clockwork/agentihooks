from typing import Any

from nats.js.api import DeliverPolicy

from scripts.stream_keeper import alone
from scripts.stream_keeper.alone import listed


async def takes_what_one_reader_sent(js: Any, stream: str) -> list[tuple[int, str]]:
    # ruleid: keeper-reads-a-list-whole
    return await listed(js, stream, DeliverPolicy.ALL)


async def from_another_module(js: Any, stream: str) -> list[tuple[int, str]]:
    # ruleid: keeper-reads-a-list-whole
    return await alone.listed(js, stream, DeliverPolicy.LAST_PER_SUBJECT)


async def whole(js: Any, stream: str, policy: DeliverPolicy, last: int) -> list[tuple[int, str]]:
    # ok: keeper-reads-a-list-whole
    return await listed(js, stream, policy)
