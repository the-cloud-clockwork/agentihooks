"""The lab queue changes its jobs the same on Redis, by its scripts, and on NATS records, by its steps."""

import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from scripts.ci_lab import queue
from tests.ci_lab.test_queue import unit
from tests.events.nats_server import running
from tests.inbox.records_backend import hold, opened

ROOT = Path(__file__).resolve().parents[2]
WITHOUT_NATS = """
import sys
sys.modules["nats"] = None
import fakeredis
from scripts.ci_lab.queue import Queue
from scripts.ci_lab.units import Unit
jobs = Queue(fakeredis.FakeRedis(decode_responses=True))
print(*jobs.enqueue([Unit("test", "a", ("tests/a.py::t",), "")], "head", {}), len(jobs.pending()))
print("scripts.inbox.record_client" in sys.modules)
"""
QUEUE_FILES = (
    "tests/ci_lab/test_queue.py",
    "tests/ci_lab/test_leases.py",
    "tests/ci_lab/test_queue_retention.py",
    "tests/ci_lab/test_queue_retirement.py",
    "tests/ci_lab/test_retry.py",
    "tests/ci_lab/test_retirement_boundaries.py",
    "tests/ci_lab/test_scheduler_obsolete_merged.py",
)


@pytest.fixture(scope="module")
def url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    with running(tmp_path_factory.mktemp("lab") / "nats") as found:
        yield found


@pytest.fixture(params=["redis", "records"])
def client(request: pytest.FixtureRequest) -> Iterator[Any]:
    import fakeredis

    if request.param == "redis":
        yield fakeredis.FakeRedis(decode_responses=True)
        return
    with opened(request.getfixturevalue("url"), f"lab-{abs(hash(request.node.name))}") as records:
        yield records


@pytest.mark.feature("lab-queue-on-records")
def test_a_large_grade_is_enqueued_in_order_and_again_once_its_jobs_crashed(client: Any) -> None:
    jobs = queue.Queue(client)
    units = [unit(f"u{number:04}") for number in range(1_000)]
    names = [f"head:test:{one.key}" for one in units]

    assert jobs.enqueue(units, "head", {}) == names
    assert jobs.pending() == names
    assert jobs.enqueue(units, "head", {}) == []

    pipe = client.pipeline(transaction=False)
    for name in names:
        pipe.hset(f"{queue.PREFIX}job:{name}", mapping={"state": "done", "outcome": "crash"})
    pipe.delete(f"{queue.PREFIX}pending", f"{queue.PREFIX}head:head:pending")
    pipe.sadd(f"{queue.PREFIX}head:head:done", *names)
    pipe.execute()
    assert jobs.enqueue(units, "head", {}) == names
    assert jobs.pending() == names
    assert jobs.members("head", "pending") == set(names)
    assert jobs.members("head", "done") == set()


@pytest.mark.feature("lab-queue-on-records")
def test_the_queue_works_on_plain_redis_where_nats_is_not_installed() -> None:
    environ = {name: value for name, value in os.environ.items() if name != "AGENTIHOOKS_SWARM_STORE"}
    found = subprocess.run(
        [sys.executable, "-c", WITHOUT_NATS], cwd=ROOT, env=environ, capture_output=True, text=True, check=True
    )
    assert found.stdout.split() == ["head:test:a", "1", "False"]


@pytest.mark.feature("lab-queue-on-records")
@pytest.mark.parametrize("name", QUEUE_FILES)
def test_the_queue_tests_hold_on_records(url: str, name: str, tmp_path: Path) -> None:
    hold(url, name, tmp_path / "stored")
