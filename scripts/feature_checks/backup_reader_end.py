"""Live check that the reader of the message server backups ends where the stream did, played on a made up server. No
connection is opened."""

import asyncio
import json
from collections.abc import Sequence
from contextlib import aclosing, suppress
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, Mock

STREAM = "KV_probe"
FIRST, LAST = 3, 4


def _message(number: int, sequence: int) -> Any:
    place = SimpleNamespace(sequence=SimpleNamespace(consumer=number, stream=sequence))
    return SimpleNamespace(headers={}, metadata=place)


def _heartbeat(sent: int, passed: int) -> Any:
    from scripts.events import nats_batch

    headers = {nats_batch.STATUS: nats_batch.CONTROL, nats_batch.SENT: str(sent), nats_batch.PASSED: str(passed)}
    return SimpleNamespace(headers=headers, reply="")


async def _read(answers: Sequence[Any]) -> list[int]:
    """The sequences read from a stream that holds FIRST to LAST, when its server sends answers and then nothing."""
    from nats.errors import TimeoutError as BusTimeout

    from scripts.events import nats_batch

    counted = LAST - FIRST + 1
    consumer = {"name": "reader", "num_pending": counted, "delivered": {"consumer_seq": 0}}
    stream: dict[str, Any] = {"state": {"last_seq": LAST}, "cluster": {"leader": "leader", "replicas": []}}

    async def request(subject: str, payload: bytes, timeout: float) -> Any:
        return SimpleNamespace(data=json.dumps(stream if ".STREAM.INFO." in subject else consumer))

    sub = AsyncMock(subject="inbox", next_msg=AsyncMock(side_effect=[*answers, BusTimeout]))
    nc = Mock(max_payload=1_000_000, new_inbox=lambda: "inbox", request=request, _user_jwt_cb=None)
    nc.subscribe, nc.publish = AsyncMock(return_value=sub), AsyncMock()
    js = cast(Any, SimpleNamespace(_nc=nc, _prefix="$JS.API"))
    found: list[int] = []
    async with aclosing(nats_batch.messages_from(js, STREAM, 1)) as messages:
        async for message in messages:
            found.append(message.metadata.sequence.stream)
    return found


def told() -> bool:
    """Whether a heartbeat before the first message ends no read, and one past the last message ends a read whose last
    message went before it was sent."""
    from nats.errors import TimeoutError as BusTimeout

    early = [_heartbeat(0, FIRST - 1), _message(1, FIRST), _message(2, LAST)]
    gone = [_message(1, FIRST), _heartbeat(1, LAST)]
    with suppress(BusTimeout):
        return asyncio.run(_read(early)) == [FIRST, LAST] and asyncio.run(_read(gone)) == [FIRST]
    return False
