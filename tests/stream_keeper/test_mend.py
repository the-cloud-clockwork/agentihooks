import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import nats
import nats.errors
import pytest
from nats.aio.client import Client

from scripts.stream_keeper import alone, mend
from tests.events.nats_server import running

STREAM = "KV_kept"
CONFIG = {
    "name": STREAM,
    "subjects": ["$KV.kept.>"],
    "max_msgs_per_subject": 1,
    "discard": "new",
    "allow_msg_ttl": True,
}
K1, K2, K3 = "$KV.kept.one", "$KV.kept.two", "$KV.kept.three"


async def written(url: str, *records: tuple[str, bytes, dict[str, str] | None]) -> Client:
    client = await nats.connect(url)
    js = client.jetstream()
    await js.add_stream(config=None, **CONFIG)
    for subject, body, headers in records:
        await js.publish(subject, body, headers=headers)
    return client


async def shown(live: Client, subject: str) -> mend.Record:
    found = await mend.last(live, STREAM, subject)
    assert found is not None
    return found


def test_what_the_copies_hold_newer_is_written_back_and_a_write_after_the_return_is_left_alone(tmp_path: Path) -> None:
    async def scene(copy_url: str, live_url: str) -> None:
        early = [(K1, b"first", None), (K2, b"second", None)]
        copy = await written(copy_url, *early, (K1, b"third", None), (K3, b"fourth", {"KV-Operation": "DEL"}))
        live = await written(live_url, *early, (K2, b"after the return", None))
        try:
            floor = mend.Floor(2)
            wanted = dict[str, tuple[int, str]]()
            mend.take(wanted, "new", (await alone.held(copy, STREAM)).subjects)
            mend.take(wanted, "old", {K1: 1, K2: 2})
            assert wanted == {K1: (3, "new"), K2: (2, "new"), K3: (4, "new")}

            lack = mend.lacking(wanted, await alone.held(live, STREAM), floor, frozenset())
            assert lack == {K1: (3, "new", 1), K3: (4, "new", 0)}
            done = await mend.write_back(live, {"new": copy}, STREAM, lack)

            assert sorted(done.written) == [K1, K3] and done.raced == []
            assert (await shown(live, K1)).digest == mend.Record(K1, {}, b"third").digest
            assert (await shown(live, K3)).digest == mend.Record(K3, {"KV-Operation": "DEL"}, b"fourth").digest
            assert (await shown(live, K3)).headers["KV-Operation"] == "DEL"
            assert (await shown(live, K2)).data == b"after the return"
            assert (
                await mend.missing(live, STREAM, wanted, await alone.held(live, STREAM), floor, done, frozenset()) == []
            )
        finally:
            await copy.close()
            await live.close()

    with running(tmp_path / "copy") as copy_url, running(tmp_path / "live") as live_url:
        asyncio.run(scene(copy_url, live_url))


def test_a_record_another_write_came_before_is_not_overwritten_and_a_lost_one_is_named(tmp_path: Path) -> None:
    async def scene(copy_url: str, live_url: str) -> None:
        copy = await written(copy_url, (K1, b"first", None), (K2, b"second", None))
        live = await written(live_url, (K1, b"raced", None))
        try:
            wanted, floor = {K1: (1, "new"), K2: (2, "new")}, mend.Floor(0)
            done = await mend.write_back(live, {"new": copy}, STREAM, {K1: (1, "new", 0)})

            assert done.raced == [K1] and done.written == {}
            assert (await shown(live, K1)).data == b"raced"
            now = await alone.held(live, STREAM)
            assert await mend.missing(live, STREAM, wanted, now, floor, done, frozenset()) == [K2]
            assert await mend.missing(live, STREAM, wanted, now, floor, done, frozenset({K2})) == []
            assert await mend.last(live, STREAM, K3) is None
        finally:
            await copy.close()
            await live.close()

    with running(tmp_path / "copy") as copy_url, running(tmp_path / "live") as live_url:
        asyncio.run(scene(copy_url, live_url))


def test_a_stream_made_anew_holds_nothing_that_counts_below_the_hold() -> None:
    kept, anew = mend.Floor(10), mend.Floor(0, 25)

    assert [kept.newer(sequence) for sequence in (10, 11)] == [False, True]
    assert [anew.newer(sequence) for sequence in (0, 25, 26)] == [False, False, True]
    live = alone.Held(21, 26, {K1: 22, K2: 26})
    assert mend.lacking({K1: (5, "a"), K2: (6, "a"), K3: (7, "a")}, live, anew, frozenset({K3})) == {K1: (5, "a", 22)}


@pytest.mark.feature("keeper-knows-the-end-of-its-leaders-own-log")
def test_a_record_of_the_leaders_own_log_above_the_floor_is_no_write_after_the_return() -> None:
    floor = mend.Floor(5, 0, frozenset({7}))
    live = alone.Held(1, 9, {K1: 7, K2: 9, K3: 3}, 3)
    wanted = {K1: (12, "nats-2"), K2: (11, "nats-2"), K3: (3, "nats-1")}

    assert (floor.newer(7), floor.newer(9), floor.newer(5)) == (False, True, False)
    assert mend.lacking(wanted, live, floor, frozenset()) == {K1: (12, "nats-2", 7)}


@pytest.mark.feature("keeper-knows-where-its-own-log-parts-from-the-newest-copy")
def test_a_key_that_shows_an_own_log_record_the_newest_copy_does_not_hold_is_written_back_at_the_same_sequence() -> (
    None
):
    live = alone.Held(1, 9, {K1: 7, K2: 8}, 2)
    wanted = {K1: (7, "nats-2"), K2: (8, "nats-2")}
    own = frozenset({7, 8})

    assert mend.lacking(wanted, live, mend.Floor(5, 0, own), frozenset()) == {}
    assert mend.lacking(wanted, live, mend.Floor(5, 0, own, frozenset({7})), frozenset()) == {K1: (7, "nats-2", 7)}


@pytest.mark.feature("keeper-knows-the-end-of-its-leaders-own-log")
def test_the_time_the_servers_stored_a_record_and_the_last_record_of_a_stream_is_read(tmp_path: Path) -> None:
    async def scene(url: str) -> None:
        client = await written(url, (K1, b"one", None), (K2, b"two", None))
        try:
            first, second = await mend.stored(client, STREAM, 1), await mend.stored(client, STREAM, 2)
            assert first <= second == await mend.ended(client, STREAM)
            assert first.tzinfo is not None and second.year >= 2026
        finally:
            await client.close()

    with running(tmp_path / "live") as url:
        asyncio.run(scene(url))


@pytest.mark.feature("keeper-writes-a-record-back-plain")
def test_a_record_of_an_atomic_write_is_written_back_as_one_plain_write() -> None:
    """The swarm writes its records in atomic batches, and a stored record keeps the batch headers. Sent again they
    open a batch nobody commits: the servers answer with an empty body and store nothing."""
    batch = {"Nats-Batch-Id": "one write", "Nats-Batch-Sequence": "1", "Nats-Batch-Commit": "1"}
    held = mend.Record(K1, {**batch, "KV-Operation": "DEL"}, b"body")
    sent = dict[str, str]()

    class Live:
        async def request(self, subject: str, data: bytes, timeout: float, headers: dict[str, str]) -> SimpleNamespace:
            sent.update(headers)
            return SimpleNamespace(data=b"" if "Nats-Batch-Id" in headers else b'{"seq": 7}')

    assert asyncio.run(mend.put(cast(Client, Live()), held, 3)) == 7
    assert sent == {"KV-Operation": "DEL", mend.EXPECTED: "3"}
    assert held.digest == mend.Record(K1, {"KV-Operation": "DEL"}, b"body").digest


def test_a_refusal_carries_the_number_the_servers_gave_it_and_none_when_no_answer_came() -> None:
    class Says:
        def __init__(self, answer: bytes) -> None:
            self.answer = answer

        async def request(self, subject: str, data: bytes, timeout: float) -> SimpleNamespace:
            if not self.answer:
                raise nats.errors.TimeoutError
            return SimpleNamespace(data=self.answer)

    no_place = b'{"error": {"code": 503, "err_code": 10075, "description": "peer remap failed"}}'

    with pytest.raises(mend.Refused, match="peer remap failed") as refused:
        asyncio.run(mend.ask(cast(Client, Says(no_place)), "STREAM.PEER.REMOVE.KV_kept", {"peer": "nats-0"}))
    with pytest.raises(mend.Refused, match="TimeoutError") as unheard:
        asyncio.run(mend.ask(cast(Client, Says(b"")), "STREAM.UPDATE.KV_kept"))

    assert (refused.value.code, unheard.value.code) == (10075, 0)


def test_a_record_written_back_with_a_lifetime_that_has_ended_since_is_not_missing() -> None:
    wanted, floor = {K1: (5, "a"), K2: (6, "a")}, mend.Floor(4)
    done = mend.Mended({K1: ("digest", 11), K2: ("digest", 12)}, [], {K1})
    now = alone.Held(1, 12, {})

    lost = asyncio.run(mend.missing(cast(Client, None), STREAM, wanted, now, floor, done, frozenset()))

    assert lost == [K2]


def test_a_record_whose_lifetime_ended_in_its_copy_before_it_was_read_is_neither_written_nor_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    said = ["{'code': 404, 'err_code': 10037, 'description': 'no message found'}", "TimeoutError"]

    async def at(client: None, stream: str, sequence: int) -> mend.Record:
        raise mend.Refused(f"STREAM.MSG.GET.{stream}: {said[0]}")

    monkeypatch.setattr(mend, "at", at)
    nobody, lack = cast(Client, None), {K1: (5, "a", 0)}

    done = asyncio.run(mend.write_back(nobody, {"a": nobody}, STREAM, lack))

    assert done.ended == {K1} and done.written == {}
    now, floor = alone.Held(1, 9, {}), mend.Floor(4)
    assert asyncio.run(mend.missing(nobody, STREAM, {K1: (5, "a")}, now, floor, done, frozenset())) == []
    said.reverse()
    with pytest.raises(mend.Refused, match="TimeoutError"):
        asyncio.run(mend.write_back(nobody, {"a": nobody}, STREAM, lack))
