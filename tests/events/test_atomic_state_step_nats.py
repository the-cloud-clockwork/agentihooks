"""A document of the atomic state store is written the same in memory, by the double, and on NATS records, by the step."""

import random
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from scripts.events.bus import StateConflict
from scripts.events.redis_state import AtomicStateStore
from tests.events.nats_server import running
from tests.inbox.records_backend import hold, opened

ABOUT_REDIS_ALONE = """
test_atomic_scheduler_state.py::test_another_writer_changing_the_bucket_cannot_starve_one_document
test_atomic_scheduler_state.py::test_atomic_writes_preserve_row_bytes_projections_and_deletion[False]
test_state_projection.py::test_a_write_raises_its_revision_inside_its_one_transaction[AtomicStateStore]
"""
LEFT_OUT = [f"tests/events/{name}" for name in ABOUT_REDIS_ALONE.split()]


@pytest.fixture(scope="module")
def url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    with running(tmp_path_factory.mktemp("state") / "nats") as found:
        yield found


def answer(act: Callable[[], int]) -> int | str:
    try:
        return act()
    except StateConflict as refused:
        return str(refused)


@pytest.mark.feature("atomic-state-on-records")
def test_random_writes_answer_and_store_the_same(url: str) -> None:
    from tests.store_double import StoreDouble

    pick, answers = random.Random(9), list[int | str]()
    memory: Any = StoreDouble()
    with opened(url, "documents") as records:
        plain = [AtomicStateStore(client, "documents") for client in (memory, records)]
        shown = [
            AtomicStateStore(client, "documents", projection=lambda value: value[:2]) for client in (memory, records)
        ]
        for number in range(150):
            stores, key = pick.choice((plain, plain, shown, shown, shown)), pick.choice(("a", "b", "c"))
            held = stores[0].get(key)
            revision = pick.choice((held.revision if held else 0, held.revision if held else 0, 1))
            act, value = pick.choice(("create", "update", "update", "delete")), f"text {number}".encode()
            if pick.random() < 0.1:
                for client in (memory, records):
                    client.incr(plain[0].revision_key)
            found: list[int | str] = []
            for store in stores:
                if act == "create":
                    found.append(answer(lambda store=store: store.create(key, value)))
                elif act == "update":
                    found.append(answer(lambda store=store: store.update(key, value, revision)))
                else:
                    found.append(answer(lambda store=store: store.delete(key, revision)))
            assert found[0] == found[1], (number, act)
            assert sorted(records.keys("*")) == sorted(memory.keys("*"))
            for name in (plain[0]._current, plain[0]._projected):
                assert records.hgetall(name) == memory.hgetall(name)
            for name in (plain[0]._revision, plain[0]._published):
                assert records.get(name) == memory.get(name)
            answers.append(found[0])
    assert sum(isinstance(found, int) for found in answers) > 30
    assert sum(isinstance(found, str) for found in answers) > 30


@pytest.mark.feature("atomic-state-on-records")
@pytest.mark.parametrize("name", ["test_atomic_scheduler_state.py", "test_redis_state.py", "test_state_projection.py"])
def test_the_state_tests_hold_on_records(url: str, name: str, tmp_path: Path) -> None:
    hold(url, f"tests/events/{name}", tmp_path / "stored", LEFT_OUT)
