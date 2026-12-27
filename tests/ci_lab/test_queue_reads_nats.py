"""An ask of a lab worker reads what changed in the waiting queue since the last one, and hands out the same jobs."""

import random
import time
from collections.abc import Iterator
from typing import Any

import pytest

from scripts.ci_lab import queue
from scripts.inbox import store_calls
from tests.ci_lab.test_queue import found, unit
from tests.events.nats_server import running
from tests.inbox.records_backend import opened

ASKS = 100
WAITING = 600


@pytest.fixture(scope="module")
def url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    with running(tmp_path_factory.mktemp("lab-reads") / "nats") as address:
        yield address


@pytest.fixture
def client(url: str, request: pytest.FixtureRequest) -> Iterator[Any]:
    with opened(url, f"lab-reads-{abs(hash(request.node.name))}") as records:
        yield records


def _received(client: Any) -> int:
    return client.store.records.bus._nc.stats["in_msgs"]


def _walk(jobs: queue.Queue) -> list[tuple[str, queue.Job | None]]:
    return [(name, read()) for name, read in jobs.waiting()]


def _cut(bus: Any) -> None:
    """Drop the connection to the server and return once the client has it back."""

    async def drop() -> None:
        bus._nc._transport._io_writer.transport.abort()

    bus._loop.run(drop())
    ends = time.monotonic() + 20
    while not (bus._nc.stats["reconnects"] and bus._nc.is_connected):
        assert time.monotonic() < ends
        time.sleep(0.05)


@pytest.mark.feature("lab-queue-reads-changes")
def test_a_hundred_asks_read_the_queue_once_and_then_only_what_changed(client: Any) -> None:
    jobs = queue.Queue(client)
    names = jobs.enqueue([unit(f"u{number:04}") for number in range(WAITING)], "head", {})
    handed: list[str] = []
    before = _received(client)
    assert next(jobs.waiting())[0] == names[0]
    whole = _received(client) - before
    later = 0
    for number in range(ASKS):
        before = _received(client)
        name, read = next(jobs.waiting())
        job = read()
        later += _received(client) - before
        assert job is not None and jobs.claim(job, "w", f"token-{number}", 100, 50)
        handed.append(name)
    assert handed == names[:ASKS]
    assert whole > 256
    assert later <= 12 * ASKS


@pytest.mark.feature("lab-queue-reads-changes")
def test_a_hundred_asks_of_an_unchanged_queue_read_one_record_each(client: Any) -> None:
    jobs = queue.Queue(client)
    names = jobs.enqueue([unit(f"u{number:04}") for number in range(WAITING)], "head", {})
    assert [name for name, _ in jobs.waiting()] == names
    before = _received(client)
    for _ in range(ASKS):
        assert [name for name, _ in jobs.waiting()] == names
    assert _received(client) - before <= 2 * ASKS


@pytest.mark.feature("lab-enqueue-reads-parts-together")
def test_letting_many_units_in_asks_the_store_a_few_times_and_keeps_their_order(client: Any) -> None:
    jobs, asked = queue.Queue(client), store_calls.Count()
    earlier = jobs.enqueue([unit(f"u{number:04}") for number in range(WAITING)], "head", {})
    more = [unit(f"v{number:04}") for number in range(300)]
    with store_calls.into(asked):
        added = jobs.enqueue([unit("u0000"), *more], "head", {})
    assert added == [f"head:test:{one.key}" for one in more]
    assert jobs.pending() == earlier + added
    assert jobs.members("head", "pending") == {*earlier, *added}
    assert asked.calls <= 12


@pytest.mark.feature("lab-queue-reads-changes")
def test_the_kept_queue_equals_a_fresh_read_after_every_change_of_another_writer(client: Any) -> None:
    kept, writer = queue.Queue(client), queue.Queue(client)
    chance = random.Random(16546)
    writer.enqueue([unit(f"u{number:04}") for number in range(WAITING)], "head", {}, rank=queue.RANKS - 1)
    _walk(kept)
    for turn in range(30):
        name = chance.choice(writer.pending())
        match turn % 5:
            case 0:
                assert writer.claim(found(writer, name), "w", "tok", 100, 50)
                assert writer.reap(found(writer, name), 100, 1) == "pending"
            case 1:
                assert writer.retire([name]) == [name]
            case 2:
                writer.enqueue([unit(f"new-{turn}")], "other", {}, rank=chance.randrange(queue.RANKS))
            case 3:
                writer.enqueue([found(writer, name).unit], name.partition(":")[0], {}, rank=0)
            case _:
                assert writer.claim(found(writer, name), "w", "tok", 100, 50)
                assert writer.finish(found(writer, name), "tok", "passed")
                assert writer.retry(found(writer, name))
        fresh = [(job, found(writer, job)) for job in writer.client.zrange(f"{queue.PREFIX}pending", 0, -1)]
        assert _walk(kept) == fresh


@pytest.mark.feature("lab-queue-reads-changes")
def test_the_whole_queue_is_read_again_after_a_restart_and_a_lost_connection(client: Any) -> None:
    jobs = queue.Queue(client)
    names = jobs.enqueue([unit(f"u{number:04}") for number in range(WAITING)], "head", {})
    before = _received(client)
    first = _walk(jobs)
    whole = _received(client) - before
    assert [name for name, _ in first] == names and whole > WAITING
    _cut(client.store.records.bus)
    before = _received(client)
    assert _walk(jobs) == first
    assert _received(client) - before >= whole - 5
    before = _received(client)
    assert _walk(queue.Queue(client)) == first
    assert _received(client) - before > WAITING
