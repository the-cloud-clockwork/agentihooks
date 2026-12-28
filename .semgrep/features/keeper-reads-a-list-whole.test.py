from typing import Any

from nats.js.api import DeliverPolicy

import scripts.stream_keeper.alone as lone
from scripts.stream_keeper import alone
from scripts.stream_keeper import alone as copies
from scripts.stream_keeper.alone import listed
from scripts.stream_keeper.alone import listed as one_reader


async def under_another_name(js: Any, stream: str) -> list[tuple[int, str]]:
    # ruleid: keeper-reads-a-list-whole
    return await one_reader(js, stream, DeliverPolicy.ALL)


async def from_a_module_under_another_name(js: Any, stream: str) -> list[tuple[int, str]]:
    # ruleid: keeper-reads-a-list-whole
    return await copies.listed(js, stream, DeliverPolicy.ALL)


async def from_the_module_by_its_whole_name(js: Any, stream: str) -> list[tuple[int, str]]:
    # ruleid: keeper-reads-a-list-whole
    return await lone.listed(js, stream, DeliverPolicy.ALL)


async def takes_what_one_reader_sent(js: Any, stream: str) -> list[tuple[int, str]]:
    # ruleid: keeper-reads-a-list-whole
    return await listed(js, stream, DeliverPolicy.ALL)


async def from_another_module(js: Any, stream: str) -> list[tuple[int, str]]:
    # ruleid: keeper-reads-a-list-whole
    return await alone.listed(js, stream, DeliverPolicy.LAST_PER_SUBJECT)


async def whole(js: Any, stream: str, policy: DeliverPolicy, last: int) -> list[tuple[int, str]]:
    # ok: keeper-reads-a-list-whole
    return await listed(js, stream, policy)
