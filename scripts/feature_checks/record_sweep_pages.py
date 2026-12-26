"""Live check that the installed sweep of unused records reads page after page, and that the page reader below it ends a
page with what the leader held when the page began."""

import asyncio
import json
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock, Mock, call


def _page_ends_at_an_expired_check() -> bool:
    """Whether a page is over though the leader counted a check behind its last message that expired unsent."""
    from nats.errors import TimeoutError as BusTimeout

    from scripts.events import nats_batch

    place = SimpleNamespace(sequence=SimpleNamespace(stream=4, consumer=1))
    held = SimpleNamespace(subject="probe.key", data=b"", headers={}, metadata=place)
    info = {"name": "reader", "num_pending": 2, "delivered": {"consumer_seq": 0}}
    answer = SimpleNamespace(data=json.dumps({**info, "state": {"last_seq": 4}, "cluster": {"leader": "leader"}}))

    async def read() -> tuple[list[str], int]:
        sub = AsyncMock(subject="inbox", next_msg=AsyncMock(side_effect=[held, BusTimeout()]))
        nc = Mock(max_payload=1_000_000, new_inbox=lambda: "inbox", _user_jwt_cb=None)
        nc.subscribe, nc.request, nc.publish = AsyncMock(return_value=sub), AsyncMock(return_value=answer), AsyncMock()
        js = cast(Any, SimpleNamespace(_nc=nc, _prefix="$JS.API"))
        found, after = await nats_batch.page_from(js, "probe", "probe.>", 1, 5)
        return [*found], after

    try:
        return asyncio.run(read()) == (["probe.key"], 0)
    except BusTimeout:
        return False


def _reads_on_from_its_place() -> bool:
    """Whether the sweep reads page after page from its kept place and never lists every part."""
    from scripts.inbox.record_client import GATE, ON_RECORDS
    from scripts.inbox.record_sweep import PARTS, Sweeper
    from scripts.inbox.records import Record

    def get(key: str) -> Record:
        return Record(ON_RECORDS.encode() if key == GATE else b"3", 1)

    def many(keys: list[str]) -> dict[str, Record]:
        return dict.fromkeys(keys, Record(None, 0))

    records = cast(Any, MagicMock())
    records.get.side_effect, records.many.side_effect = get, many
    records.stored.side_effect = [({f"{PARTS}.probe.0a.f": 5}, 6), ({}, 0)]
    records.names.return_value = []
    swept = Sweeper(records).sweep()
    listed = call(PARTS) in records.names.call_args_list
    return swept is not None and records.stored.call_args_list == [call(3), call(6)] and not listed


def paged() -> bool:
    return _reads_on_from_its_place() and _page_ends_at_an_expired_check()
