"""A short program asks the leader of the records once how far it is and reads every key against that answer."""

import json
import secrets
import time
from collections import Counter
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from nats.errors import TimeoutError as BusTimeout

from scripts.events.request_counts import RequestCounts
from scripts.inbox import hook_records
from scripts.inbox.record_store import Answering
from scripts.inbox.records import GATE, Record
from tests.events.nats_server import running

pytestmark = pytest.mark.wall_clock

GET, INFO = "STREAM.MSG.GET", "STREAM.INFO"


@pytest.fixture(scope="module")
def url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    with running(tmp_path_factory.mktemp("marks") / "nats") as found:
        yield found


@pytest.fixture
def bus(url: str) -> Iterator[Any]:
    from scripts.events.config import BusConfig
    from scripts.events.factory import open_bus

    opened = open_bus(BusConfig(backend="nats", url=url))
    yield opened
    opened.close()


@pytest.fixture
def bucket(bus: Any) -> str:
    """A bucket with its gate and one record, held."""
    name = f"marks-{secrets.token_hex(4)}"
    writer = Answering(bus, name)
    writer.provision()
    writer.run(lambda step: step.put(GATE, b"open"))
    writer.run(lambda step: step.put("held", b"one"))
    return name


def brief(bus: Any, bucket: str) -> hook_records.Brief:
    return hook_records.Brief(bus, "", "", bucket)


def asked[T](bus: Any, folder: Path, read: Callable[[], T]) -> tuple[T, Counter[str], int]:
    """What read gave, how often it made each kind of request, and how many requests failed."""
    counts = RequestCounts(folder / "counts")
    counts.attach(bus._nc)
    found = read()
    kinds: Counter[str] = Counter()
    failed = 0
    for row in counts.take():
        kinds[row["subject"].split(" ")[0].rsplit(".", 1)[0]] += row["requests"]
        failed += row["errors"]
    return found, kinds, failed


class Behind:
    """A server that answers what it held when it was first asked, for the next times answers."""

    def __init__(self, records: Any) -> None:
        self.answer: Callable[..., Any] = records._answer
        self.first: Any = None
        self.times = self.stale = 0

    async def __call__(self, subjects: list[str], **start: int) -> Any:
        if self.first is None:
            self.first = await self.answer(subjects, **start)
            return self.first
        if self.times:
            self.times -= 1
            self.stale += 1
            return self.first
        return await self.answer(subjects, **start)


def behind(monkeypatch: pytest.MonkeyPatch, reader: hook_records.Brief) -> Behind:
    server = Behind(reader.records)
    monkeypatch.setattr(reader.records, "_answer", server)
    return server


@pytest.mark.feature("hooks-ask-the-leader-once")
def test_a_short_program_reads_single_keys_without_a_request_to_the_leader_for_each(
    bus: Any, bucket: str, tmp_path: Path
) -> None:
    reader = brief(bus, bucket)

    def read() -> list[Record]:
        return [reader.get(key) for key in ("held", "absent", "absent-too", "held")]

    found, kinds, failed = asked(bus, tmp_path, read)

    assert [record.value for record in found] == [b"one", None, None, b"one"]
    assert [found[1].revision, found[2].revision] == [0, 0]
    assert (kinds[GET], kinds[INFO], failed) == (0, 1, 0)


@pytest.mark.feature("hooks-ask-the-leader-once")
def test_a_short_program_asks_the_leader_once_for_all_its_reads(bus: Any, bucket: str, tmp_path: Path) -> None:
    reader = brief(bus, bucket)

    def read() -> list[Any]:
        return [reader.at_once(["held", "absent"]), reader.many(["absent", "held"]), reader.below("")]

    found, kinds, failed = asked(bus, tmp_path, read)

    assert found[0][0]["held"].value == found[1]["held"].value == found[2]["held"].value == b"one"
    assert (kinds[GET], kinds[INFO], failed) == (0, 1, 0)


@pytest.mark.feature("hooks-ask-the-leader-once")
def test_a_short_program_sees_its_own_write_from_no_server_that_holds_less(
    bus: Any, bucket: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    reader = brief(bus, bucket)
    server = behind(monkeypatch, reader)
    assert reader.get("held").value == b"one"
    reader.records.run(lambda step: step.put("held", b"two"))
    server.times = 2

    found = reader.get("held")

    assert (found.value, server.stale) == (b"two", 2)


@pytest.mark.feature("hooks-ask-the-leader-once")
def test_a_later_read_never_shows_less_than_an_earlier_one(
    bus: Any, bucket: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    reader = brief(bus, bucket)
    server = behind(monkeypatch, reader)
    assert reader.get("held").value == b"one"
    Answering(bus, bucket).run(lambda step: step.put("held", b"two"))
    assert reader.get("held").value == b"two"
    server.times = 1

    found = reader.get("held")

    assert (found.value, server.stale) == (b"two", 1)


@pytest.mark.feature("hooks-ask-the-leader-once")
def test_a_server_that_stays_behind_is_not_believed_and_the_leader_is_asked(
    bus: Any, bucket: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    reader = brief(bus, bucket)
    server = behind(monkeypatch, reader)
    assert reader.get("held").value == b"one"
    reader.records.run(lambda step: step.put("held", b"two"))
    server.times = 1000

    found, kinds, _ = asked(bus, tmp_path, lambda: reader.get("held"))

    assert (found.value, kinds[GET]) == (b"two", 1)
    assert server.stale >= 1


@pytest.mark.feature("hooks-ask-the-leader-once")
def test_a_write_whose_answer_was_lost_is_settled_by_no_server_that_holds_less(
    bus: Any, bucket: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    reader = brief(bus, bucket)
    server = behind(monkeypatch, reader)
    assert reader.get("held").value == b"one"
    publish = reader.records._publish

    async def lost_after(messages: Any, name: str) -> None:
        needed = reader.records._needed
        await publish(messages, name)
        reader.records._needed, server.times = needed, 2
        raise BusTimeout

    monkeypatch.setattr(reader.records, "_publish", lost_after)

    reader.records.run(lambda step: step.put("held", b"two"))

    assert (reader.get("held").value, server.stale) == (b"two", 2)


@pytest.mark.feature("hooks-ask-the-leader-once")
def test_the_leader_is_asked_again_once_its_answer_is_older_than_it_is_believed(
    bus: Any, bucket: str, tmp_path: Path
) -> None:
    reader = Answering(bus, bucket, believed_s=1.0)

    def read() -> list[Record]:
        first = reader.get("held")
        time.sleep(1.2)
        return [first, reader.get("held"), reader.get("absent")]

    found, kinds, failed = asked(bus, tmp_path, read)

    assert [record.value for record in found] == [b"one", b"one", None]
    assert (kinds[GET], kinds[INFO], failed) == (0, 2, 0)


@pytest.mark.feature("hooks-ask-the-leader-once")
def test_a_reader_that_is_not_of_a_short_program_reads_one_key_from_the_leader(
    bus: Any, bucket: str, tmp_path: Path
) -> None:
    reader = Answering(bus, bucket)

    found, kinds, _ = asked(bus, tmp_path, lambda: [reader.get("held"), reader.get("absent")])

    assert [record.value for record in found] == [b"one", None]
    assert (kinds[GET], kinds[INFO]) == (2, 0)


@pytest.mark.feature("hooks-ask-the-leader-once")
def test_a_short_program_needs_every_record_of_a_step_it_stored(bus: Any, bucket: str) -> None:
    reader = brief(bus, bucket)

    def store(step: Any) -> None:
        for key in ("first", "second", "third"):
            step.put(key, b"stored")

    reader.records.run(store)

    stored = Answering(bus, bucket).many(["first", "second", "third"])
    assert reader.records._needed >= max(record.revision for record in stored.values())


@pytest.mark.feature("hooks-ask-the-leader-once")
def test_what_changed_below_a_name_comes_from_no_server_that_holds_less(
    bus: Any, bucket: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    reader = brief(bus, bucket)
    server = behind(monkeypatch, reader)
    writer = Answering(bus, bucket)
    writer.run(lambda step: step.put("box.first", b"1"))
    assert set(reader.since("box", 0, 0) or {}) == {"box.first"}
    writer.run(lambda step: step.put("box.second", b"2"))
    assert reader.get("held").value == b"one"
    server.times = 1

    found = reader.since("box", 0, 0)

    assert (set(found or {}), server.stale) == ({"box.first", "box.second"}, 1)


@pytest.mark.feature("hooks-ask-the-leader-once")
def test_a_stored_answer_that_names_no_sequence_has_the_leader_asked_again(
    bus: Any, bucket: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    reader = brief(bus, bucket)
    assert reader.get("held").value == b"one"
    request = bus._nc.request

    async def unnumbered(subject: str, payload: bytes = b"", *args: Any, **kwargs: Any) -> Any:
        answer = await request(subject, payload, *args, **kwargs)
        if subject.startswith("$KV.") and answer.data:
            stored: dict[str, Any] = json.loads(answer.data)
            answer.data = json.dumps({key: value for key, value in stored.items() if key != "seq"}).encode()
        return answer

    monkeypatch.setattr(bus._nc, "request", unnumbered)
    reader.records.run(lambda step: step.put("held", b"two"))

    found, kinds, _ = asked(bus, tmp_path, lambda: reader.get("held"))

    assert (found.value, kinds[INFO]) == (b"two", 1)


@pytest.mark.feature("hooks-ask-the-leader-once")
def test_a_bucket_without_a_gate_reads_a_key_it_lacks_from_the_leader(bus: Any, tmp_path: Path) -> None:
    name = f"marks-{secrets.token_hex(4)}"
    writer = Answering(bus, name)
    writer.provision()
    writer.run(lambda step: step.put("held", b"one"))
    reader = brief(bus, name)

    found, kinds, _ = asked(bus, tmp_path, lambda: [reader.get("absent"), reader.get("held")])

    assert [record.value for record in found] == [None, b"one"]
    assert (found[0].revision, kinds[GET]) == (0, 1)
