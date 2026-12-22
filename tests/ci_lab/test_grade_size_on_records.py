import time
import warnings
from collections.abc import Callable, Iterator
from functools import partial
from pathlib import Path
from typing import Any

import pytest

from scripts.ci_lab import scheduler
from tests.events import nats_server

UNITS = 18_070
KEY = f"{scheduler.GRADES}size"
HEAD = "a" * 40


@pytest.fixture
def client(tmp_path: Path) -> Iterator[Any]:
    from scripts.events import nats
    from scripts.events.config import BusConfig
    from scripts.inbox.record_client import GATE, ON_RECORDS, StoreClient
    from scripts.inbox.record_store import Answering

    with nats_server.running(tmp_path / "jetstream") as url:
        bus = nats.open_bus(BusConfig(backend="nats", url=url))
        records = Answering(bus, "grades")
        records.provision()
        records.run(lambda step: step.put(GATE, ON_RECORDS.encode()))
        yield StoreClient(None, lambda: records)
        bus.close()


def _slot(number: int, attempt: int = 0) -> dict[str, Any]:
    key = f"{number:064x}"
    names = [f"tests/area_{number % 97}/test_file_{number}.py::test_case_{part}_{'x' * 90}" for part in range(18)]
    return {
        "kind": "test",
        "key": key,
        "manifest_digest": key,
        "members": names,
        "job": f"{HEAD}:test:{key}",
        "outcome": "passed" if attempt else "",
        "attempt": attempt,
    }


def _document(units: dict[str, Any], conclusion: str | None = None) -> dict[str, Any]:
    return {"run": "size", "tier": 1, "conclusion": conclusion, "units": units}


def test_a_grade_of_the_largest_production_size_is_stored_read_changed_and_closed(client: Any) -> None:
    said: list[str] = []

    def timed(name: str, call: Callable[[], Any]) -> Any:
        began = time.monotonic()
        try:
            answer, ended = call(), "ok"
        except Exception as error:
            answer, ended = None, f"{type(error).__name__}: {str(error)[:200]}"
        said.append(f"{name}: {time.monotonic() - began:.2f} s, {ended}")
        return answer

    def save(units: dict[str, Any], conclusion: str | None = None) -> Any:
        stage = partial(scheduler.stage_grade, document=_document(units, conclusion))
        return client.transaction(stage, KEY)

    units = {f"u{number}": _slot(number) for number in range(UNITS)}
    timed("first write", lambda: save(units))
    held = timed("read whole", lambda: client.hgetall(KEY)) or {}
    size = sum(len(name) + len(value) for name, value in held.items())
    said.append(f"held {len(held)} fields, {size / 1e6:.1f} MB")
    for changed in (1, 400, 900, 1_100):
        units = {**units, **{f"u{number}": _slot(number, changed) for number in range(changed)}}
        timed(f"change of {changed} units", lambda: save(units))
    timed("close", lambda: save(units, "success"))
    closed = timed("read after close", lambda: client.hgetall(KEY)) or {}
    size = sum(len(name) + len(value) for name, value in closed.items())
    said.append(f"after close {len(closed)} fields, {size / 1e6:.1f} MB, note {'unit:names left out' in closed}")
    small = {f"u{number}": _slot(number) for number in range(990)}
    timed("delete", lambda: client.delete(KEY))
    timed("first write of 990 units", lambda: save(small))
    timed("close of 990 units", lambda: save(small, "success"))
    warnings.warn("GRADE SIZE | " + " | ".join(said), stacklevel=1)
    assert len(held) == UNITS + 4
