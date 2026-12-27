import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import nats
import pytest
from nats.aio.client import Client

from scripts.events.nats import KV_HISTORY
from scripts.stream_keeper import alone, mend
from tests.events.nats_server import running

STREAM = "KV_history"
CONFIG = {
    "name": STREAM,
    "subjects": ["$KV.history.>"],
    "max_msgs_per_subject": KV_HISTORY,
    "discard": "new",
    "allow_msg_ttl": True,
}
K1, K2 = "$KV.history.one", "$KV.history.two"


async def written(url: str, *records: tuple[str, bytes, dict[str, str] | None]) -> Client:
    client = await nats.connect(url)
    js = client.jetstream()
    await js.add_stream(config=None, **CONFIG)
    for subject, body, headers in records:
        await js.publish(subject, body, headers=headers)
    return client


async def every(live: Client, subject: str) -> list[bytes]:
    return [record.data for record, _ in await mend.tail(live, STREAM, 1) if record.subject == subject]


@pytest.mark.feature("keeper-mends-a-stream-that-keeps-a-history")
def test_the_tail_above_the_floor_of_a_standing_copy_is_written_back_in_order_and_a_subject_keeps_its_older_records(
    tmp_path: Path,
) -> None:
    async def scene(copy_url: str, live_url: str) -> None:
        early = [(K1, b"v1", None), (K2, b"w1", None)]
        copy = await written(copy_url, *early, (K1, b"v2", None), (K1, b"v3", None), (K2, b"w2", None))
        live = await written(live_url, *early)
        try:
            above = await mend.tail(copy, STREAM, 3)
            assert [record.data for record, _ in above] == [b"v2", b"v3", b"w2"]
            assert [sequence for _, sequence in above] == [3, 4, 5]

            held = (await alone.held(live, STREAM)).subjects
            done = await mend.write_history(live, STREAM, above, held, set(), 5, 0.01)

            assert len(done.written) == 3
            assert await every(live, K1) == [b"v1", b"v2", b"v3"]
            assert await every(live, K2) == [b"w1", b"w2"]
            assert await mend.missing_history(live, STREAM, done) == []
        finally:
            await copy.close()
            await live.close()

    with running(tmp_path / "copy") as copy_url, running(tmp_path / "live") as live_url:
        asyncio.run(scene(copy_url, live_url))


@pytest.mark.feature("keeper-mends-a-stream-that-keeps-a-history")
def test_a_stream_made_anew_gets_every_record_of_the_newest_copy_in_order_sixty_four_of_one_key_included(
    tmp_path: Path,
) -> None:
    async def scene(copy_url: str, live_url: str) -> None:
        copy = await written(
            copy_url, *[(K1, str(number).encode(), None) for number in range(KV_HISTORY)], (K2, b"w", None)
        )
        live = await nats.connect(live_url)
        await live.jetstream().add_stream(config=None, **CONFIG)
        try:
            above = await mend.tail(copy, STREAM, 1)
            assert len(above) == KV_HISTORY + 1
            assert [sequence for _, sequence in above] == list(range(1, KV_HISTORY + 2))

            done = await mend.write_history(live, STREAM, above, {}, set(), 5, 0.01)

            assert len(done.written) == KV_HISTORY + 1
            assert await every(live, K1) == [str(number).encode() for number in range(KV_HISTORY)]
            assert await every(live, K2) == [b"w"]
            assert await mend.missing_history(live, STREAM, done) == []
        finally:
            await copy.close()
            await live.close()

    with running(tmp_path / "copy") as copy_url, running(tmp_path / "live") as live_url:
        asyncio.run(scene(copy_url, live_url))


@pytest.mark.feature("keeper-mends-a-stream-that-keeps-a-history")
def test_a_subject_a_write_after_the_return_has_reached_is_left_alone_and_named_as_raced(tmp_path: Path) -> None:
    async def scene(copy_url: str, live_url: str) -> None:
        early = [(K1, b"v1", None), (K2, b"w1", None)]
        copy = await written(copy_url, *early, (K1, b"v2", None), (K1, b"v3", None))
        live = await written(live_url, *early, (K1, b"raced", None))
        try:
            above = await mend.tail(copy, STREAM, 3)
            floor = mend.Floor(2)
            live_held = (await alone.held(live, STREAM)).subjects
            raced = {subject for subject, shown in live_held.items() if floor.newer(shown)}
            assert raced == {K1}

            done = await mend.write_history(live, STREAM, above, live_held, raced, 5, 0.01)

            assert done.written == [] and raced == {K1}
            assert await every(live, K1) == [b"v1", b"raced"]
        finally:
            await copy.close()
            await live.close()

    with running(tmp_path / "copy") as copy_url, running(tmp_path / "live") as live_url:
        asyncio.run(scene(copy_url, live_url))


@pytest.mark.feature("keeper-mends-a-stream-that-keeps-a-history")
def test_a_record_with_a_lifetime_that_ended_breaks_no_later_record_of_its_subject(tmp_path: Path) -> None:
    async def scene(copy_url: str, live_url: str) -> None:
        copy = await written(copy_url, (K1, b"lapsing", {mend.TTL: "1s"}))
        live = await nats.connect(live_url)
        await live.jetstream().add_stream(config=None, **CONFIG)
        try:
            await asyncio.sleep(1.5)
            js = copy.jetstream()
            await js.publish(K1, b"after")
            await js.publish(K2, b"other")

            above = await mend.tail(copy, STREAM, 1)
            assert [record.data for record, _ in above] == [b"after", b"other"]

            done = await mend.write_history(live, STREAM, above, {}, set(), 5, 0.01)

            assert await every(live, K1) == [b"after"] and await every(live, K2) == [b"other"]
            assert await mend.missing_history(live, STREAM, done) == []
        finally:
            await copy.close()
            await live.close()

    with running(tmp_path / "copy") as copy_url, running(tmp_path / "live") as live_url:
        asyncio.run(scene(copy_url, live_url))


@pytest.mark.feature("keeper-mends-a-stream-that-keeps-a-history")
def test_a_put_refused_once_is_asked_again_and_a_put_that_arrived_unanswered_is_not_written_twice() -> None:
    class Flaky:
        def __init__(self) -> None:
            self.puts = 0

        async def request(
            self, subject: str, data: bytes, timeout: float, headers: dict[str, str] | None = None
        ) -> SimpleNamespace:
            if subject.startswith("$JS.API.STREAM.MSG.GET"):
                held = {"message": {"subject": K1, "seq": 11, "hdrs": "", "data": ""}}
                return SimpleNamespace(data=json.dumps(held).encode())
            self.puts += 1
            if self.puts == 1:
                raise OSError("no answer reached the keeper")
            return SimpleNamespace(data=json.dumps({"error": {"err_code": mend.WRONG_SEQUENCE}}).encode())

    flaky = Flaky()
    record = mend.Record(K1, {}, b"v2")

    done = asyncio.run(mend.write_history(cast(Client, flaky), STREAM, [(record, 3)], {K1: 1}, set(), 3, 0.0))

    assert done.written == [] and flaky.puts == 2


@pytest.mark.feature("keeper-mends-a-stream-that-keeps-a-history")
def test_the_read_back_names_a_record_that_differs(monkeypatch: pytest.MonkeyPatch) -> None:
    async def at(client: object, stream: str, sequence: int) -> mend.Record:
        return mend.Record(K1, {}, b"on the live stream now")

    monkeypatch.setattr(mend, "at", at)
    done = mend.HistoryMended([(K1, 5, mend.Record(K1, {}, b"as the copy held it").digest, False)])

    lost = asyncio.run(mend.missing_history(cast(Client, None), STREAM, done))

    assert lost == [f"{K1}@5"]
