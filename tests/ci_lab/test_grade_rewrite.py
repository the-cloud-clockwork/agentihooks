import threading
from collections.abc import Iterator
from functools import partial
from pathlib import Path
from typing import Any

import pytest

from scripts.ci_lab import grade_expiry, scheduler
from scripts.ci_lab.grade_hash import closed_fields, grade_fields
from tests.events import nats_server

UNITS = 1_100
RUN = "large"
KEY = scheduler.GRADES + RUN


def _document(units: int, held: bool, conclusion: str = "") -> dict[str, Any]:
    slots = {
        f"test:{number}": {
            "kind": "test",
            "key": str(number),
            "manifest_digest": "d" * 64,
            "members": [f"tests/a.py::t{number}"],
            "job": f"head:test:{number}",
            "held": held and number < UNITS,
        }
        for number in range(units)
    }
    return {"run": RUN, "tier": 3, "conclusion": conclusion, "units": slots}


def _save(client: Any, document: dict[str, Any]) -> Any:
    return client.transaction(partial(scheduler.stage_grade, document=document), KEY)


@pytest.fixture
def redis() -> Any:
    import fakeredis

    return fakeredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True)


@pytest.fixture
def records(tmp_path: Path) -> Iterator[Any]:
    from scripts.events import nats
    from scripts.events.config import BusConfig
    from scripts.inbox.record_client import GATE, ON_RECORDS, StoreClient
    from scripts.inbox.record_store import Answering

    with nats_server.running(tmp_path / "jetstream") as url:
        buses = [nats.open_bus(BusConfig(backend="nats", url=url)) for _ in range(2)]
        opened = [Answering(bus, "grades") for bus in buses]
        opened[0].provision()
        opened[0].run(lambda step: step.put(GATE, ON_RECORDS.encode()))
        yield [StoreClient(None, lambda store=store: store) for store in opened]
        for bus in buses:
            bus.close()


@pytest.mark.feature("lab-grade-rewrite")
@pytest.mark.parametrize(("changed", "anew"), [(scheduler.REWRITTEN, False), (scheduler.REWRITTEN + 1, True)])
def test_a_grade_is_written_anew_only_once_more_than_900_of_its_fields_change(
    redis: Any, changed: int, anew: bool
) -> None:
    fields = {f"unit:{number}": "old" for number in range(UNITS)}
    redis.hset(KEY, mapping=fields)
    after = {name: "new" if number < changed - 1 else "old" for number, name in enumerate(list(fields)[:-1])}
    pipe = redis.pipeline()
    scheduler.stage_fields(pipe, KEY, fields, after)

    assert [call[0][0] for call in pipe.command_stack] == (["DEL", "HSET"] if anew else ["HSET", "HDEL"])
    pipe.execute()
    assert redis.hgetall(KEY) == after


@pytest.mark.feature("lab-grade-rewrite")
def test_a_reader_on_records_sees_a_large_grade_whole_while_it_is_admitted_and_closed(records: list[Any]) -> None:
    writer, reader = records
    held, admitted = _document(UNITS + 5, True), _document(UNITS + 5, False)
    closed = {**admitted, "conclusion": "success"}
    states = [grade_fields(held), grade_fields(admitted), closed_fields(closed)]
    _save(writer, held)
    seen: list[int] = []
    wrong: list[int] = []
    done = threading.Event()

    def read() -> None:
        while not done.is_set():
            found = reader.hgetall(KEY)
            if found in states:
                seen.append(states.index(found))
            else:
                wrong.append(len(found))

    watching = threading.Thread(target=read)
    watching.start()
    try:
        _save(writer, admitted)
        _save(writer, closed)
        for _ in range(2):
            _save(writer, closed)
    finally:
        done.set()
        watching.join(30)

    assert not wrong
    assert seen
    assert seen == sorted(seen)
    assert reader.hgetall(KEY) == states[2]
    assert 0 < writer.ttl(KEY) <= grade_expiry.CLOSED_S
    assert not writer.hexists(scheduler.RECORDS, RUN)
