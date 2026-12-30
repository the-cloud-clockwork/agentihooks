import asyncio
import json
import time
from collections.abc import Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from urllib.parse import urlsplit

import nats
import pytest
from nats.aio.client import Client
from nats.aio.msg import Msg
from nats.errors import Error as NatsError
from nats.errors import TimeoutError as NatsTimeout
from nats.js import JetStreamContext
from nats.js.api import PubAck
from nats.js.errors import NoStreamResponseError, NotFoundError

from scripts.stream_keeper import alone
from tests.events.nats_server import binary, cluster, running

STREAM = "KV_kept"
CONFIG = {"name": STREAM, "subjects": ["$KV.kept.>"], "max_msgs_per_subject": 1, "storage": "file"}
RECORDS, HELD_BACK = 60, 60_000


async def written(js: JetStreamContext, subject: str, body: bytes, deadline_s: float = 30) -> PubAck:
    """Write one record. A stream of several copies can stand a moment without a leader; a write no server took
    then was not stored, so it is written again."""
    stop = time.monotonic() + deadline_s
    while True:
        try:
            return await js.publish(subject, body)
        except NoStreamResponseError:
            if time.monotonic() >= stop:
                raise
            await asyncio.sleep(0.1)


async def filled(url: str, replicas: int) -> dict[str, int]:
    """Make the stream and write keys, one of them three times; the sequence each key ends on."""
    client = await nats.connect(url)
    try:
        js = client.jetstream()
        await js.add_stream(config=None, **CONFIG, num_replicas=replicas)
        last = dict[str, int]()
        for key in ("a", "b", "a", "c", "a"):
            last[f"$KV.kept.{key}"] = (await written(js, f"$KV.kept.{key}", key.encode())).seq
        return last
    finally:
        await client.close()


async def listed(url: str) -> alone.Held:
    client = await nats.connect(url)
    try:
        return await alone.held(client, STREAM)
    finally:
        await client.close()


def test_the_checksum_is_the_one_a_server_writes_beside_its_metadata(tmp_path: Path) -> None:
    with running(tmp_path / "store", on_disk=True) as url:
        asyncio.run(filled(url, 1))

    meta = tmp_path / "store" / "jetstream" / "$G" / "streams" / STREAM / "meta.inf"
    assert alone.checksum(STREAM, meta.read_bytes()) == meta.with_name("meta.sum").read_text()


@pytest.mark.feature("keeper-test-setup-writes-again-what-no-server-took")
def test_a_write_no_server_took_is_written_again_and_every_key_ends_on_its_sequence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    publish, refused = JetStreamContext.publish, list[str]()

    async def without_a_leader_once(js: JetStreamContext, subject: str, *args: Any, **options: Any) -> PubAck:
        if not refused:
            refused.append(subject)
            raise NoStreamResponseError
        return await publish(js, subject, *args, **options)

    monkeypatch.setattr(JetStreamContext, "publish", without_a_leader_once)

    with running(tmp_path / "store", on_disk=True) as url:
        last = asyncio.run(filled(url, 1))

    assert refused == ["$KV.kept.a"]
    assert last == {"$KV.kept.a": 5, "$KV.kept.b": 2, "$KV.kept.c": 4}


async def leads(url: str) -> int:
    """The number of the server that leads the stream. Its store holds every acknowledged write; a follower's can
    lack the last ones, since two of three servers acknowledge a write."""
    client = await nats.connect(url)
    try:
        group = (await client.jetstream().stream_info(STREAM)).cluster
        assert group is not None and group.leader
        return int(group.leader.rsplit("-", 1)[1])
    finally:
        await client.close()


def test_a_copy_of_one_of_three_is_read_by_a_lone_server_with_the_sequence_of_every_subject(tmp_path: Path) -> None:
    with cluster(tmp_path / "three") as urls:
        last = asyncio.run(filled(urls[0], 3))
        leader = asyncio.run(leads(urls[0]))

    copy = alone.secure(tmp_path / "three" / "stores" / f"store-{leader}", tmp_path / "copy", "$G", STREAM)

    assert json.loads((copy / "jetstream" / "$G" / "streams" / STREAM / "meta.inf").read_text())["num_replicas"] == 1
    assert not list(copy.rglob(alone.STATE_FILE))
    with alone.opened(copy, binary()) as url:
        assert asyncio.run(listed(url)) == alone.Held(2, 5, last, 3)


@pytest.mark.feature("keeper-mends-a-stream-that-keeps-a-history")
def test_every_record_of_a_stream_that_keeps_a_history_is_listed_with_its_sequence_and_subject(tmp_path: Path) -> None:
    long = CONFIG | {"name": "KV_long", "subjects": ["$KV.long.>"], "max_msgs_per_subject": 3}

    async def scene(url: str) -> tuple[list[tuple[int, str]], list[tuple[int, str]]]:
        client = await nats.connect(url)
        try:
            js = client.jetstream()
            await js.add_stream(config=None, **long)
            empty = await alone.rows(client, "KV_long")
            for key in ("a", "b", "a", "a", "a"):
                await js.publish(f"$KV.long.{key}", key.encode())
            return empty, await alone.rows(client, "KV_long")
        finally:
            await client.close()

    with running(tmp_path / "store", on_disk=True) as url:
        empty, rows = asyncio.run(scene(url))

    assert empty == []
    assert rows == [(2, "$KV.long.b"), (3, "$KV.long.a"), (4, "$KV.long.a"), (5, "$KV.long.a")]
    assert rows[1][1] is rows[2][1] is rows[3][1]


def test_a_copy_of_a_named_account_is_served_under_that_account(tmp_path: Path) -> None:
    with running(tmp_path / "store", on_disk=True) as url:
        last = asyncio.run(filled(url, 1))
    source = tmp_path / "store" / "jetstream"
    (source / "$G").rename(source / "ACME")

    copy = alone.secure(tmp_path / "store", tmp_path / "copy", "ACME", STREAM)

    with alone.opened(copy, binary(), "ACME") as url:
        assert asyncio.run(listed(url)).subjects == last
        assert not (copy / "alone.conf").exists()
    with alone.opened(copy, binary(), "ACME") as again:
        assert urlsplit(again).password not in (None, "keeper", urlsplit(url).password)


def test_a_damaged_copy_is_refused_and_left_as_it_is(tmp_path: Path) -> None:
    with running(tmp_path / "store", on_disk=True) as url:
        asyncio.run(filled(url, 1))
    meta = tmp_path / "store" / "jetstream" / "$G" / "streams" / STREAM / "meta.inf"
    meta.write_bytes(meta.read_bytes().replace(b'"num_replicas":1', b'"num_replicas":3'))
    before = meta.read_bytes()

    with pytest.raises(alone.NotACopy, match="the checksum does not match"):
        alone.stand_alone(tmp_path / "store" / "jetstream")

    assert meta.read_bytes() == before
    with pytest.raises(alone.NotACopy, match="no stream under"):
        alone.stand_alone(tmp_path / "nothing")


def test_a_copy_during_which_the_server_wrote_to_the_stream_is_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "store" / "jetstream" / "$G" / "streams" / STREAM / "msgs").mkdir(parents=True)
    sizes = iter(range(10))
    monkeypatch.setattr(alone, "listing", lambda folder: [("msgs/1.blk", next(sizes), 0)])

    with pytest.raises(alone.NotACopy, match="changed while they were copied"):
        alone.secure(tmp_path / "store", tmp_path / "copy", "$G", STREAM)


@pytest.mark.parametrize(("left", "sent"), [(4, 1), (0, 2)])
def test_a_list_of_a_copy_that_ends_early_is_an_error_and_never_a_shorter_list(
    monkeypatch: pytest.MonkeyPatch, left: int, sent: int
) -> None:
    """The server still counts records to send, or it sent one the list never took."""

    class Reader:
        sent = 0

        async def next_msg(self, timeout: float) -> SimpleNamespace:
            if self.sent:
                raise NatsTimeout
            self.sent += 1
            place = SimpleNamespace(sequence=SimpleNamespace(stream=1), num_pending=4)
            return SimpleNamespace(subject="$KV.kept.a", metadata=place)

        async def unsubscribe(self) -> None:
            self.sent = -1

        async def consumer_info(self) -> SimpleNamespace:
            return SimpleNamespace(num_pending=left, delivered=SimpleNamespace(consumer_seq=sent))

    class Context:
        def __init__(self, client: object, timeout: float) -> None:
            self.reader = Reader()

        async def stream_info(self, stream: str) -> SimpleNamespace:
            return SimpleNamespace(state=SimpleNamespace(messages=5, first_seq=1, last_seq=5))

        async def subscribe(self, subject: str, **options: object) -> Reader:
            return self.reader

    monkeypatch.setattr(alone, "JetStreamContext", Context)

    with pytest.raises(NatsTimeout):
        asyncio.run(alone.held(cast(Client, None), STREAM))


class Behind:
    """Stands in for servers whose readers end early: each reader sends the records up to its own end and counts
    nothing left there, as one on a copy that has not taken the last writes does. The stream itself counts `last`
    as its last record and holds the records `holds`. Each look at the stream after its count finds as many copies
    in sight behind as `lagging` says next, none once it is used up, beside one copy out of sight that is behind."""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        ends: list[int],
        last: int,
        holds: set[int],
        lagging: Sequence[int] = (),
        backwards: bool = False,
    ) -> None:
        self.ends, self.asked, self.did = ends, list[int](), list[tuple[str, int]]()
        servers, left = self, list(lagging)

        class Reader:
            def __init__(self, end: int) -> None:
                self.end, self.sent = end, 0

            async def next_msg(self, timeout: float) -> SimpleNamespace:
                if self.sent == self.end:
                    raise NatsTimeout
                self.sent += 1
                at = self.end - self.sent + 1 if backwards else self.sent
                place = SimpleNamespace(sequence=SimpleNamespace(stream=at), num_pending=self.end - self.sent)
                return SimpleNamespace(subject=f"$KV.kept.{at}", metadata=place)

            async def unsubscribe(self) -> None:
                return None

            async def consumer_info(self) -> SimpleNamespace:
                return SimpleNamespace(num_pending=0, delivered=SimpleNamespace(consumer_seq=self.sent))

        class Context:
            def __init__(self, client: object, timeout: float) -> None:
                return None

            async def stream_info(self, stream: str) -> SimpleNamespace:
                counted = not servers.did
                behind = 0 if counted else left.pop(0) if left else 0
                servers.did.append(("counted" if counted else "looked", behind))
                copies = [SimpleNamespace(current=number >= behind, offline=False) for number in range(2)]
                copies.append(SimpleNamespace(current=False, offline=True))
                return SimpleNamespace(
                    state=SimpleNamespace(messages=len(holds), first_seq=1, last_seq=last),
                    cluster=SimpleNamespace(replicas=copies),
                )

            async def subscribe(self, subject: str, **options: object) -> Reader:
                end = servers.ends.pop(0) if len(servers.ends) > 1 else servers.ends[0]
                servers.did.append(("listed", end))
                return Reader(end)

            async def get_msg(self, stream: str, seq: int, subject: str, next: bool) -> SimpleNamespace:
                servers.asked.append(seq)
                above = sorted(one for one in holds if one >= seq)
                if not (above and next and subject == ">"):
                    raise NotFoundError(code=404, err_code=alone.NO_MESSAGE, description="no message found")
                return SimpleNamespace(seq=above[0])

        monkeypatch.setattr(alone, "JetStreamContext", Context)
        monkeypatch.setattr(alone, "LIST_AGAIN_S", 0.0, raising=False)


def records(upto: int) -> dict[str, int]:
    return {f"$KV.kept.{number}": number for number in range(1, upto + 1)}


@pytest.mark.feature("keeper-lists-a-stream-whole")
@pytest.mark.parametrize("ends", [[3, 5], [0, 4, 5]])
def test_a_list_that_ends_before_a_record_the_stream_holds_is_read_again_until_it_is_whole(
    monkeypatch: pytest.MonkeyPatch, ends: list[int]
) -> None:
    servers = Behind(monkeypatch, list(ends), last=5, holds={1, 2, 3, 4, 5})

    found = asyncio.run(alone.held(cast(Client, None), STREAM))

    assert found == alone.Held(1, 5, records(5), 5)
    assert servers.asked == [end + 1 for end in ends[:-1]]


@pytest.mark.feature("keeper-lists-a-stream-whole")
def test_every_record_of_a_stream_with_a_history_is_read_again_too_when_its_list_ends_early(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    Behind(monkeypatch, [2, 5], last=5, holds={1, 2, 3, 4, 5})

    found = asyncio.run(alone.rows(cast(Client, None), STREAM))

    assert found == [(number, f"$KV.kept.{number}") for number in range(1, 6)]


@pytest.mark.feature("keeper-lists-a-stream-whole")
def test_a_list_that_stays_short_of_the_stream_is_an_error_and_never_a_shorter_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    servers = Behind(monkeypatch, [3], last=5, holds={1, 2, 3, 4, 5})

    with pytest.raises(NatsError, match="ends at record 3 and the stream holds record 4"):
        asyncio.run(alone.held(cast(Client, None), STREAM))

    assert servers.asked == [4] * alone.LIST_TRIES


@pytest.mark.feature("keeper-lists-a-stream-whole")
def test_a_short_list_is_read_again_once_no_copy_in_sight_is_behind_its_leader(monkeypatch: pytest.MonkeyPatch) -> None:
    """A reader the servers put on a copy still behind would end short again; a copy out of sight gets no reader."""
    servers = Behind(monkeypatch, [3, 5], last=5, holds={1, 2, 3, 4, 5}, lagging=[2, 1, 0])

    found = asyncio.run(alone.held(cast(Client, None), STREAM))

    assert found == alone.Held(1, 5, records(5), 5)
    assert servers.did == [("counted", 0), ("listed", 3), ("looked", 2), ("looked", 1), ("looked", 0), ("listed", 5)]


@pytest.mark.feature("keeper-lists-a-stream-whole")
def test_a_copy_that_stays_behind_holds_a_short_list_up_no_longer_than_the_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    servers = Behind(monkeypatch, [3, 5], last=5, holds={1, 2, 3, 4, 5}, lagging=[1] * 9)
    monkeypatch.setattr(alone, "LEVEL_S", 0.0, raising=False)

    found = asyncio.run(alone.held(cast(Client, None), STREAM))

    assert found == alone.Held(1, 5, records(5), 5)
    assert servers.did == [("counted", 0), ("listed", 3), ("looked", 1), ("listed", 5)]


@pytest.mark.feature("keeper-lists-a-stream-whole")
def test_a_list_read_again_is_said_with_the_record_it_ended_at_and_the_record_the_stream_holds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    Behind(monkeypatch, [3, 4, 5], last=5, holds={1, 2, 3, 4, 5})
    said = list[tuple[str, dict[str, Any]]]()

    def told(step: str, what: Any) -> None:
        said.append((step, dict(what)))

    found = asyncio.run(alone.held(cast(Client, None), STREAM, said=told))
    rows = asyncio.run(alone.rows(cast(Client, None), STREAM, said=told))

    assert found == alone.Held(1, 5, records(5), 5) and len(rows) == 5
    assert said == [(alone.AGAIN, {"ends": 3, "holds": 4}), (alone.AGAIN, {"ends": 4, "holds": 5})]


@pytest.mark.feature("keeper-lists-a-stream-whole")
def test_a_stream_that_is_gone_is_not_taken_for_a_stream_with_no_record_above_the_list() -> None:
    class Answers:
        def __init__(self, code: int, words: str) -> None:
            self.code, self.words = code, words

        async def get_msg(self, stream: str, seq: int, subject: str, next: bool) -> SimpleNamespace:
            raise NotFoundError(code=404, err_code=self.code, description=self.words)

    none_above = cast(JetStreamContext, Answers(alone.NO_MESSAGE, "no message found"))
    gone = cast(JetStreamContext, Answers(10059, "stream not found"))

    assert asyncio.run(alone.beyond(none_above, STREAM, 3)) == 0
    with pytest.raises(NotFoundError, match="stream not found"):
        asyncio.run(alone.beyond(gone, STREAM, 3))


@pytest.mark.feature("keeper-lists-a-stream-whole")
def test_a_list_reaches_its_highest_record_wherever_in_the_list_that_record_came(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    servers = Behind(monkeypatch, [5], last=5, holds={1, 2, 3, 4, 5}, backwards=True)

    found = asyncio.run(alone.held(cast(Client, None), STREAM))

    assert found == alone.Held(1, 5, records(5), 5)
    assert servers.asked == []


@pytest.mark.feature("keeper-lists-a-stream-whole")
@pytest.mark.parametrize("holds", [{1, 2, 3}, {1, 2, 3, 6}])
def test_a_list_is_whole_when_the_stream_holds_nothing_more_that_it_counted(
    monkeypatch: pytest.MonkeyPatch, holds: set[int]
) -> None:
    """The last records ended in the stream after it counted them, or the next one was written after the count."""
    servers = Behind(monkeypatch, [3], last=5, holds=holds)

    found = asyncio.run(alone.held(cast(Client, None), STREAM))

    assert found == alone.Held(1, 5, records(3), len(holds))
    assert servers.asked == [4]


@pytest.mark.feature("keeper-lists-a-stream-whole")
def test_a_reader_cut_short_on_a_stream_of_three_copies_is_read_again_by_what_the_servers_say_it_holds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real servers say what the stream holds; the first reader is ended after one record as a copy behind ends."""
    subscribe, readers = JetStreamContext.subscribe, list[int]()

    async def subscribed(js: JetStreamContext, subject: str, **options: Any) -> JetStreamContext.PushSubscription:
        reader = await subscribe(js, subject, **options)
        readers.append(len(readers))
        took = reader.next_msg

        async def next_msg(timeout: float | None = 1.0) -> Any:
            one = await took(timeout=timeout)
            place = SimpleNamespace(sequence=one.metadata.sequence, num_pending=0)
            return SimpleNamespace(subject=one.subject, metadata=place)

        if len(readers) == 1:
            monkeypatch.setattr(reader, "next_msg", next_msg)
        return reader

    monkeypatch.setattr(JetStreamContext, "subscribe", subscribed)
    monkeypatch.setattr(alone, "LIST_AGAIN_S", 0.0, raising=False)

    with cluster(tmp_path / "three") as urls:
        last = asyncio.run(filled(urls[0], 3))
        found = asyncio.run(listed(urls[0]))

    assert found == alone.Held(2, 5, last, 3)
    assert readers == [0, 1]


def lapse(monkeypatch: pytest.MonkeyPatch, records: int, read: int) -> list[int]:
    """Take out of the stream, as an ended lifetime does, every record the server has not sent: all of them after
    the count when `read` is 0, else those it holds back once the list has taken `read` records. The list that
    will hold how many it had sent by then."""
    subscribe, sent = JetStreamContext.subscribe, list[int]()

    async def subscribed(js: JetStreamContext, subject: str, **options: Any) -> JetStreamContext.PushSubscription:
        if not read:
            sent.append(0)
            for sequence in range(1, records + 1):
                await js.delete_msg(STREAM, sequence)
        reader = await subscribe(js, subject, **options)
        took, seen = reader.next_msg, 0

        async def next_msg(timeout: float | None = 1.0) -> Msg:
            nonlocal seen
            one = await took(timeout=timeout)
            seen += 1
            if seen == read:
                sent.append(read + await held_back(reader))
                for sequence in range(sent[0] + 1, records + 1):
                    await js.delete_msg(STREAM, sequence)
            return one

        monkeypatch.setattr(reader, "next_msg", next_msg)
        return reader

    monkeypatch.setattr(JetStreamContext, "subscribe", subscribed)
    return sent


async def held_back(reader: JetStreamContext.PushSubscription) -> int:
    """How many records wait for the list once the server sends no more."""
    waiting = -1
    while waiting != reader.pending_msgs:
        waiting = reader.pending_msgs
        await asyncio.sleep(0.5)
    return waiting


async def listed_after(url: str, records: int, size: int) -> alone.Held:
    """Make the stream, write the records, each with headers of the size, and list it."""
    client = await nats.connect(url)
    try:
        js = client.jetstream()
        await js.add_stream(config=None, **CONFIG)
        for number in range(1, records + 1):
            await js.publish(f"$KV.kept.{number}", b"", headers={"Filler": "." * size})
        return await alone.held(client, STREAM)
    finally:
        await client.close()


def test_a_stream_whose_only_record_ends_between_the_count_and_the_read_is_listed_as_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lapse(monkeypatch, 1, read=0)

    with running(tmp_path / "store", on_disk=True) as url:
        assert asyncio.run(listed_after(url, 1, 1)) == alone.Held(1, 1, {}, 1)


def test_records_that_end_before_the_server_sent_them_end_the_list_with_every_record_left(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The headers of the records fill what the server sends before the reader answers, so it holds the rest back
    after it counted them as still to come with the last record it sent. A held back server sends again with its
    next heartbeat, so a record that ended after it was sent may be listed too."""
    sent = lapse(monkeypatch, RECORDS, read=1)

    with running(tmp_path / "store", on_disk=True) as url:
        found = asyncio.run(listed_after(url, RECORDS, HELD_BACK))

    written = {f"$KV.kept.{number}": number for number in range(1, RECORDS + 1)}
    left = {f"$KV.kept.{number}": number for number in range(1, sent[0] + 1)}
    assert 1 < sent[0] < RECORDS
    assert (found.first, found.last) == (1, RECORDS)
    assert left.items() <= found.subjects.items() <= written.items()
