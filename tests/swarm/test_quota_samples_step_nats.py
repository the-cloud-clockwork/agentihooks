"""An account's quota samples are cleared, appended and trimmed the same in memory, by the double, and on NATS records,
by the step."""

import random
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from scripts.swarm import quota_samples
from scripts.swarm.quota_samples import Sample
from tests.events.nats_server import running
from tests.inbox.records_backend import hold, opened


@pytest.fixture(scope="module")
def url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    with running(tmp_path_factory.mktemp("quota") / "nats") as found:
        yield found


@pytest.mark.feature("quota-samples-on-records")
def test_random_readings_answer_and_store_the_same(url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.store_double import StoreDouble

    monkeypatch.setattr(quota_samples, "BOUND", 5)
    pick, answers, lengths = random.Random(2), set[int](), set[int]()
    memory: Any = StoreDouble()
    with opened(url, "quota") as records:
        for number in range(120):
            now, resets_at = float(number), pick.choice((number - 1, number, number + 9, number + 90, None))
            reading = Sample(number - pick.choice((0.5, 0.0, 3.0)), 50.0, resets_at, 1)
            given = pick.choice((reading, reading, reading, None))
            on_memory, on_records = (
                quota_samples.append(client, "samples", given, now) for client in (memory, records)
            )
            assert on_records == on_memory
            assert records.lrange("samples", 0, -1) == memory.lrange("samples", 0, -1)
            answers.add(on_memory)
            lengths.add(memory.llen("samples"))
    assert answers == {0, 1}
    assert max(lengths) == 5 and 0 in lengths


@pytest.mark.feature("quota-samples-on-records")
def test_the_quota_sample_tests_hold_on_records(url: str, tmp_path: Path) -> None:
    hold(url, "tests/tick/steps/test_quota_pace_sample.py", tmp_path / "stored")
