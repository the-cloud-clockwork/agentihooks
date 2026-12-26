"""A hive admits launches the same in memory, by the double, and on NATS records, by the steps."""

import random
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from scripts.hive import admission
from tests.events.nats_server import running
from tests.inbox.records_backend import hold, opened


@pytest.fixture(scope="module")
def url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    with running(tmp_path_factory.mktemp("admission") / "nats") as found:
        yield found


@pytest.mark.feature("hive-admission-on-records")
def test_random_reservations_answer_and_store_the_same(url: str) -> None:
    from tests.store_double import StoreDouble

    pick, admitted = random.Random(11), set[bool]()
    memory: Any = StoreDouble()
    key = admission.key("anton")
    with opened(url, "admission") as records:
        clients = (memory, records)
        for client in clients:
            client.zadd(key, {"s/past": 1})
        for _ in range(60):
            member, limit, act = f"s/{pick.randint(1, 8)}", pick.randint(1, 5), pick.random()
            for client in clients:
                if act < 0.2:
                    admission.record(client, "anton", member, "totals")
                elif act < 0.3:
                    admission.record(client, "anton", member)
                elif act < 0.5:
                    admission.release(client, "anton", member)
            if act >= 0.5:
                on_memory, on_records = (admission.reserve(client, "anton", member, limit) for client in clients)
                assert on_records == on_memory
                admitted.add(on_memory[0])
            assert records.zcard(key) == memory.zcard(key)
            assert set(records.zrange(key, 0, -1)) == set(memory.zrange(key, 0, -1))
            assert (records.pttl(key) > 0) == (memory.pttl(key) > 0)
        assert admission.pending(records, "anton") == admission.pending(memory, "anton")
        assert records.hgetall("totals") == memory.hgetall("totals") != {}
    assert admitted == {True, False}


@pytest.mark.feature("hive-admission-on-records")
def test_racing_launches_never_pass_the_room(url: str) -> None:
    with opened(url, "racing") as records, ThreadPoolExecutor(4) as pool:
        answers = list(pool.map(lambda number: admission.reserve(records, "anton", f"s/{number}", 3), range(12)))
        assert sum(taken for taken, _ in answers) == 3 == admission.pending(records, "anton")


@pytest.mark.feature("hive-admission-on-records")
def test_the_admission_tests_hold_on_records(url: str, tmp_path: Path) -> None:
    hold(url, "tests/hive/test_admission.py", tmp_path / "stored")
