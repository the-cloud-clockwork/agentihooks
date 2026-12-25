"""The reads of a work ledger snapshot: what each asks for, and that it returns every row once."""

import asyncio
import json
from types import SimpleNamespace
from typing import Any, Literal
from unittest.mock import AsyncMock, call, patch

import pytest
from nats.js.errors import NotFoundError

from scripts.drills import work_sources
from scripts.events import nats_batch
from scripts.inbox.store import PREFIX as INBOX
from scripts.swarm.keyspace import ROOT

pytestmark = pytest.mark.unit


class Held:
    """A stream that holds a message at each given sequence and notes where every read begins."""

    def __init__(self, *sequences: int) -> None:
        self.sequences = sequences
        self.begins: list[int] = []

    async def get_msg(self, stream: str, begin: int, *, subject: str, next: bool) -> SimpleNamespace:
        assert (stream, subject, next) == ("stream-one", "events.>", True)
        assert len(self.begins) < 20, "the read does not move on"
        self.begins.append(begin)
        for sequence in self.sequences:
            if sequence >= begin:
                return SimpleNamespace(seq=sequence)
        raise NotFoundError


def filtered_sequences(js: Held, count: int, last: int) -> list[int]:
    with patch.object(work_sources, "listed", new=AsyncMock(return_value=({"events.one": count}, last))):
        return [row.seq for row in asyncio.run(work_sources.filtered(js, "stream-one", "events.>"))]


@pytest.mark.feature("drill-work-ledger")
def test_a_listing_moves_past_a_page_shorter_than_the_overlap_and_limits_each_request() -> None:
    asked: list[tuple[str, dict[str, Any], float]] = []

    async def request(address: str, body: bytes, timeout: float) -> SimpleNamespace:
        asked.append((address, json.loads(body), timeout))
        subjects = [{"events.one": 1}, {"events.two": 2}][asked[-1][1]["offset"]]
        return SimpleNamespace(data=json.dumps({"total": 2, "state": {"last_seq": 3, "subjects": subjects}}).encode())

    js = SimpleNamespace(_prefix="$JS.API", _nc=SimpleNamespace(request=request))
    found = asyncio.run(work_sources.listed(js, "stream-one", "events.>"))
    assert found == ({"events.one": 1, "events.two": 2}, 3)
    assert asked == [
        ("$JS.API.STREAM.INFO.stream-one", {"subjects_filter": "events.>", "offset": offset}, work_sources.LIST_S)
        for offset in (0, 1)
    ]


@pytest.mark.feature("drill-work-ledger")
def test_the_latest_read_refuses_an_answer_that_does_not_pair_with_its_keys() -> None:
    row = nats_batch.Last(b"value", {}, 1)
    with (
        patch.object(work_sources, "listed", new=AsyncMock(return_value=({"state.one": 1}, 1))),
        patch.object(nats_batch, "one_by_one", new=AsyncMock(return_value=[row, row])),
        pytest.raises(ValueError, match="longer than argument 1"),
    ):
        asyncio.run(work_sources.latest(object(), "state-one"))


@pytest.mark.feature("drill-work-ledger")
def test_a_filtered_read_takes_each_message_once_and_none_that_came_after_the_listing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(work_sources, "SPAN", 2)
    js = Held(1, 3, 4)
    assert filtered_sequences(js, 2, 3) == [1, 3]
    assert sorted(js.begins) == [1, 2, 3]


@pytest.mark.feature("drill-work-ledger")
def test_a_filtered_read_takes_one_turn_of_the_reader_limit_for_each_span(monkeypatch: pytest.MonkeyPatch) -> None:
    limits: list[int] = []
    turns: list[None] = []

    class Gate(asyncio.Semaphore):
        def __init__(self, value: int) -> None:
            limits.append(value)
            super().__init__(value)

        async def acquire(self) -> Literal[True]:
            turns.append(None)
            return await super().acquire()

    monkeypatch.setattr(asyncio, "Semaphore", Gate)
    monkeypatch.setattr(work_sources, "SPAN", 2)
    assert filtered_sequences(Held(1, 2, 3, 4), 4, 4) == [1, 2, 3, 4]
    assert (limits, len(turns)) == ([nats_batch.READERS], 2)


@pytest.mark.feature("drill-work-ledger")
def test_inbox_items_come_once_each_in_batches_outside_a_transaction(monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.store_double import StoreDouble

    monkeypatch.setattr(work_sources, "ROW_BATCH", 2)
    redis: Any = StoreDouble()
    keys = [f"{INBOX}:item:one", f"{INBOX}:item:two", f"{ROOT}:hive:m1:inbox:item:three"]
    for key in keys:
        redis.hset(key, mapping={"id": key})
    redis.hset(f"{ROOT}:hive:m2:inbox:item:four", mapping={"id": "of a hive not asked for"})
    with patch.object(redis, "pipeline", wraps=redis.pipeline) as pipeline:
        rows = work_sources.inbox_items(redis, {"m1"})
    assert [row["id"] for row in rows] == sorted(keys)
    assert pipeline.call_args_list == [call(transaction=False), call(transaction=False)]
