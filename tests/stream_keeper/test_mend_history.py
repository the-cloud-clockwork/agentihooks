import asyncio
import base64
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
    held = [sequence for sequence, name in await alone.rows(live, STREAM) if name == subject]
    return [(await mend.at(live, STREAM, sequence)).data for sequence in held]


def answer(found: dict[str, object]) -> SimpleNamespace:
    return SimpleNamespace(data=json.dumps(found).encode())


def message(sequence: int, body: bytes) -> SimpleNamespace:
    held = {"subject": K1, "seq": sequence, "hdrs": "", "data": base64.b64encode(body).decode()}
    return answer({"message": held})


class Copy:
    """A copy that holds for every sequence the record `v` and the sequence, of the one key."""

    async def request(self, subject: str, data: bytes, timeout: float) -> SimpleNamespace:
        sequence = json.loads(data)["seq"]
        return message(sequence, f"v{sequence}".encode())


class Live:
    """A stream of the one key that takes a write only at the sequence the key shows, ten above its last one, and
    loses the answer of the puts whose numbers `unanswered` names."""

    def __init__(self, *held: tuple[int, bytes], unanswered: tuple[int, ...] = ()) -> None:
        self.held, self.unanswered, self.puts = list(held), unanswered, 0

    async def request(
        self, subject: str, data: bytes, timeout: float, headers: dict[str, str] | None = None
    ) -> SimpleNamespace:
        if subject.startswith("$JS.API.STREAM.MSG.GET"):
            return message(*self.held[-1])
        self.puts += 1
        if int((headers or {})[mend.EXPECTED]) != self.held[-1][0]:
            return answer({"error": {"err_code": mend.WRONG_SEQUENCE}})
        self.held.append((self.held[-1][0] + 10, data))
        if self.puts in self.unanswered:
            raise OSError("no answer reached the keeper")
        return answer({"seq": self.held[-1][0]})


def mended(live: Live, rows: list[tuple[int, str]], raced: set[str]) -> mend.HistoryMended:
    return asyncio.run(
        mend.write_history(cast(Client, live), cast(Client, Copy()), STREAM, rows, {K1: 1}, raced, (3, 0.0))
    )


@pytest.mark.feature("keeper-mends-a-stream-that-keeps-a-history")
def test_what_a_stream_with_a_history_is_owed_is_every_record_of_the_newest_copy_above_what_it_shows_of_a_subject() -> (
    None
):
    gate = "$KV.history._gate"
    rows, left = [(5, K1), (1, K1), (2, K2), (3, K1), (4, K2), (6, gate)], frozenset({gate})

    assert mend.owed(rows, {K1: 1, K2: 4, gate: 9}, set(), True, left) == [(3, K1), (5, K1)]
    assert mend.owed(rows, {K1: 3, K2: 9}, {K2}, True, left) == [(5, K1)]
    assert mend.owed(rows, {K2: 9, gate: 8}, {K2}, False, left) == [(1, K1), (3, K1), (5, K1)]
    assert mend.owed(rows, {K1: 5}, set(), False, frozenset()) == sorted(rows)
    assert mend.owed(rows, {}, set(), True, frozenset()) == sorted(rows)


@pytest.mark.feature("keeper-mends-a-stream-that-keeps-a-history")
def test_the_tail_above_the_floor_of_a_standing_copy_is_written_back_in_order_and_a_subject_keeps_its_older_records(
    tmp_path: Path,
) -> None:
    async def scene(copy_url: str, live_url: str) -> None:
        early = [(K1, b"v1", None), (K2, b"w1", None)]
        copy = await written(copy_url, *early, (K1, b"v2", None), (K1, b"v3", None), (K2, b"w2", None))
        live = await written(live_url, *early)
        try:
            held = (await alone.held(live, STREAM)).subjects
            owed = mend.owed(await alone.rows(copy, STREAM), held, set(), True, frozenset())
            assert owed == [(3, K1), (4, K1), (5, K2)]

            done = await mend.write_history(live, copy, STREAM, owed, held, set(), (5, 0.01))

            assert (len(done.written), done.owed, done.raced) == (3, 3, set())
            assert await every(live, K1) == [b"v1", b"v2", b"v3"]
            assert await every(live, K2) == [b"w1", b"w2"]
            assert await mend.missing_history(live, STREAM, done) == []
        finally:
            await copy.close()
            await live.close()

    with running(tmp_path / "copy") as copy_url, running(tmp_path / "live") as live_url:
        asyncio.run(scene(copy_url, live_url))


@pytest.mark.feature("keeper-mends-a-stream-that-keeps-a-history")
def test_a_record_below_the_floor_that_the_leading_copy_lost_is_written_back_as_the_newest_of_its_subject(
    tmp_path: Path,
) -> None:
    async def scene(copy_url: str, live_url: str) -> None:
        both = [(K1, b"v1", None), (K2, b"w1", None), (K1, b"v2", None), (K2, b"w2", None)]
        copy = await written(copy_url, *both)
        live = await written(live_url, *both)
        try:
            await live.jetstream().delete_msg(STREAM, 3)
            held = (await alone.held(live, STREAM)).subjects
            assert held == {K1: 1, K2: 4}
            owed = mend.owed(await alone.rows(copy, STREAM), held, set(), True, frozenset())
            assert owed == [(3, K1)]

            done = await mend.write_history(live, copy, STREAM, owed, held, set(), (5, 0.01))

            assert await every(live, K1) == [b"v1", b"v2"] and await every(live, K2) == [b"w1", b"w2"]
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
            owed = mend.owed(await alone.rows(copy, STREAM), {}, set(), False, frozenset())
            assert [sequence for sequence, _ in owed] == list(range(1, KV_HISTORY + 2))

            done = await mend.write_history(live, copy, STREAM, owed, {}, set(), (5, 0.01))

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
            floor = mend.Floor(2)
            live_held = (await alone.held(live, STREAM)).subjects
            raced = {subject for subject, shown in live_held.items() if floor.newer(shown)}
            assert raced == {K1}

            rows = await alone.rows(copy, STREAM)
            assert mend.owed(rows, live_held, raced, True, frozenset()) == []
            done = await mend.write_history(live, copy, STREAM, [(3, K1), (4, K1)], live_held, raced, (5, 0.01))

            assert done.written == [] and done.raced == {K1}
            assert await every(live, K1) == [b"v1", b"raced"]
        finally:
            await copy.close()
            await live.close()

    with running(tmp_path / "copy") as copy_url, running(tmp_path / "live") as live_url:
        asyncio.run(scene(copy_url, live_url))


@pytest.mark.feature("keeper-mends-a-stream-that-keeps-a-history")
def test_a_record_with_a_lifetime_that_ended_breaks_no_later_record_of_its_subject(tmp_path: Path) -> None:
    async def scene(copy_url: str, live_url: str) -> None:
        copy = await written(copy_url, (K1, b"lapsing", {mend.TTL: "3s"}))
        live = await nats.connect(live_url)
        await live.jetstream().add_stream(config=None, **CONFIG)
        try:
            js = copy.jetstream()
            await js.publish(K1, b"after")
            await js.publish(K2, b"other")
            owed = mend.owed(await alone.rows(copy, STREAM), {}, set(), False, frozenset())
            assert owed == [(1, K1), (2, K1), (3, K2)]
            await asyncio.sleep(3.5)

            done = await mend.write_history(live, copy, STREAM, owed, {}, set(), (5, 0.01))

            assert await every(live, K1) == [b"after"] and await every(live, K2) == [b"other"]
            assert (len(done.written), done.owed) == (2, 3)
            assert await mend.missing_history(live, STREAM, done) == []
        finally:
            await copy.close()
            await live.close()

    with running(tmp_path / "copy") as copy_url, running(tmp_path / "live") as live_url:
        asyncio.run(scene(copy_url, live_url))


@pytest.mark.feature("keeper-mends-a-stream-that-keeps-a-history")
def test_a_put_that_arrived_unanswered_counts_as_written_once_and_the_next_record_of_its_subject_follows() -> None:
    live = Live((1, b"v1"), unanswered=(1,))

    done = mended(live, [(2, K1), (3, K1)], set())

    assert live.held == [(1, b"v1"), (11, b"v2"), (21, b"v3")] and live.puts == 3
    assert [(subject, sequence) for subject, sequence, _, _ in done.written] == [(K1, 11), (K1, 21)]
    assert done.raced == set()


@pytest.mark.feature("keeper-mends-a-stream-that-keeps-a-history")
def test_a_write_of_another_that_came_first_ends_the_writing_of_its_subject_though_it_reads_the_same() -> None:
    for first in (b"raced", b"v2"):
        live, raced = Live((1, b"v1"), (7, first)), set[str]()

        done = mended(live, [(2, K1), (3, K1)], raced)

        assert live.held == [(1, b"v1"), (7, first)] and live.puts == 1
        assert done.written == [] and done.raced == {K1} and raced == {K1}


@pytest.mark.feature("keeper-mends-a-stream-that-keeps-a-history")
def test_a_put_the_servers_never_answer_stops_the_writing() -> None:
    class Deaf:
        async def request(self, *asked: object, **options: object) -> SimpleNamespace:
            raise OSError("no answer reached the keeper")

    with pytest.raises(mend.Refused):
        asyncio.run(
            mend.write_history(cast(Client, Deaf()), cast(Client, Copy()), STREAM, [(2, K1)], {K1: 1}, set(), (3, 0.0))
        )


@pytest.mark.feature("keeper-mends-a-stream-that-keeps-a-history")
def test_a_subject_whose_newest_record_ended_since_takes_the_next_one_after_what_it_shows_now() -> None:
    live = Live((5, b"v1"))

    done = asyncio.run(
        mend.write_history(cast(Client, live), cast(Client, Copy()), STREAM, [(2, K1)], {K1: 9}, set(), (3, 0.0))
    )

    assert live.held == [(5, b"v1"), (15, b"v2")] and live.puts == 2
    assert [(subject, sequence) for subject, sequence, _, _ in done.written] == [(K1, 15)] and done.raced == set()


@pytest.mark.feature("keeper-mends-a-stream-that-keeps-a-history")
def test_a_subject_that_refuses_every_put_at_the_sequence_it_shows_stops_the_writing() -> None:
    class Stuck(Live):
        async def request(
            self, subject: str, data: bytes, timeout: float, headers: dict[str, str] | None = None
        ) -> SimpleNamespace:
            if subject.startswith("$JS.API.STREAM.MSG.GET"):
                return message(*self.held[-1])
            self.puts += 1
            return answer({"error": {"err_code": mend.WRONG_SEQUENCE}})

    live = Stuck((1, b"v1"))

    with pytest.raises(mend.Refused, match="not written back after 3 tries"):
        mended(live, [(2, K1)], set())

    assert live.puts == 3


@pytest.mark.feature("keeper-mends-a-stream-that-keeps-a-history")
def test_the_read_back_names_a_record_that_differs(monkeypatch: pytest.MonkeyPatch) -> None:
    async def at(client: object, stream: str, sequence: int) -> mend.Record:
        return mend.Record(K1, {}, b"on the live stream now")

    monkeypatch.setattr(mend, "at", at)
    done = mend.HistoryMended([(K1, 5, mend.Record(K1, {}, b"as the copy held it").digest, False)])

    lost = asyncio.run(mend.missing_history(cast(Client, None), STREAM, done))

    assert lost == [f"{K1}@5"]
