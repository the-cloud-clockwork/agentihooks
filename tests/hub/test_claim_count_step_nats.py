"""A started execution counts one life the same in memory, by the double, and on NATS records, by the step."""

import json
import random
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from scripts.hub.claims import count_life
from tests.events.nats_server import running
from tests.inbox.records_backend import hold, opened

KEYS = ("counted", "lives", "pending")


@pytest.fixture(scope="module")
def url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    with running(tmp_path_factory.mktemp("lives") / "nats") as found:
        yield found


@pytest.mark.feature("claim-lives-on-records")
def test_random_starts_count_and_store_the_same(url: str) -> None:
    from tests.store_double import StoreDouble

    pick = random.Random(5)
    memory: Any = StoreDouble()
    answers: list[int] = []
    with opened(url, "lives") as records:
        for _ in range(60):
            task, start = pick.choice(("t1", "t2")), json.dumps([pick.choice("abcdef"), pick.randint(1, 3)])
            pending, spent = pick.choice((start, "another", None)), pick.randint(0, 3)
            for client in (memory, records):
                if pending is not None:
                    client.hset("pending", task, pending)
            on_memory, on_records = (count_life(client, KEYS, start, task, spent) for client in (memory, records))
            assert on_records == on_memory
            assert [records.hgetall(key) for key in KEYS] == [memory.hgetall(key) for key in KEYS]
            answers.append(on_memory)
    assert 0 in answers and max(answers) > 5


@pytest.mark.feature("claim-lives-on-records")
def test_the_claim_life_tests_hold_on_records(url: str, tmp_path: Path) -> None:
    hold(url, "tests/hub/test_claim_lives.py", tmp_path / "stored")
