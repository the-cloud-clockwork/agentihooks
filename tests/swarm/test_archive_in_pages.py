"""Stale executions are archived a page at a time, on Redis and on NATS records, where one step holds 1,000 changes."""

from collections.abc import Iterator
from typing import Any

import pytest

from scripts.swarm import execution, fencing
from scripts.swarm.store import RedisStore
from scripts.tick.adapters.records_redis import RedisRecords
from scripts.tick.ports.records import FencedBatch
from tests.events.nats_server import running
from tests.inbox.records_backend import opened

ROWS, KEPT = 600, 450


@pytest.fixture(params=["redis", "records"])
def store(request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory) -> Iterator[RedisStore]:
    import fakeredis

    if request.param == "redis":
        yield RedisStore(fakeredis.FakeRedis(decode_responses=True))
        return
    with running(tmp_path_factory.mktemp("archive") / "nats") as url, opened(url, "archive") as records:
        yield RedisStore(records)


def row(number: int, seat: str, state: str = "ended") -> dict[str, Any]:
    return {
        "execution_id": f"e{number}",
        "name": f"n{number}",
        "seat": seat,
        "generation": number,
        "state": state,
    }


def add(store: RedisStore, rows: list[dict[str, Any]]) -> None:
    def change(doc: dict[str, Any]) -> None:
        doc["executions"].update({row["execution_id"]: row for row in rows})

    fencing.write(store, "sw", change)


@pytest.mark.feature("executions-archived-in-pages")
def test_a_large_backlog_is_archived_and_its_names_are_indexed_in_pages(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    fencing.migrate_records(store, "sw", writers_upgraded=True)
    for start in range(0, ROWS, 100):
        add(store, [row(number, f"seat-{number}") for number in range(start, start + 100)])
    for start in range(ROWS, ROWS + KEPT, 90):
        add(store, [row(number, f"seat-{number}", "working") for number in range(start, start + 90)])
    registry = store.execution_registry
    assert registry.archive("sw") == ROWS
    found = fencing.records(store, "sw").sections("sw", ("executions", "archive"))
    assert (len(found["executions"]), len(found["archive"])) == (KEPT, ROWS)

    sizes, commit = list[int](), RedisRecords.fenced_batch

    def counted(port: RedisRecords, slug: str, batch: FencedBatch) -> int:
        sizes.append(len(batch.writes))
        return commit(port, slug, batch)

    monkeypatch.setattr(RedisRecords, "fenced_batch", counted)
    store.redis.delete(RedisRecords(store.redis).key("sw", fencing.ARCHIVED_NAMES))
    assert registry.managed("sw", f"n{ROWS - 1}")
    assert sizes == [400, 200, 1]
    assert not registry.managed("sw", "nobody")
    assert len(sizes) == 3


@pytest.mark.feature("executions-archived-in-pages")
def test_a_row_stale_only_through_a_newer_one_goes_before_it(monkeypatch: pytest.MonkeyPatch) -> None:
    import fakeredis

    monkeypatch.setattr(execution, "ARCHIVED_AT_ONCE", 1)
    store = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    add(store, [row(2, "seat"), row(1, "seat", "working")])
    assert store.execution_registry.archive("sw") == 2
    assert fencing.read_executions(store, "sw") == {}
